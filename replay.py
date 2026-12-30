"""Deterministic, local WebSocket replay experiments (Python 3.11+)."""
import argparse
import asyncio
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

EXPECTED = tuple(range(1, 11))
# (message ID, whether the ACK is deliberately lost)
SCENARIOS = {
    "normal": (),
    "offline": ((5, False),),
    "lost-ack": ((5, True),),
    "repeated": ((3, True), (7, False)),
    "multi-viewer": ((5, True),),
}
# Independent transport oracle; not computed from the scripted cuts.
TRANSPORT_EXPECTATIONS = {
    "normal": ([list(range(1, 11))], [0]),
    "offline": ([list(range(1, 6)), list(range(6, 11))], [0, 5]),
    "lost-ack": ([list(range(1, 6)), list(range(5, 11))], [0, 4]),
    "repeated": ([list(range(1, 4)), list(range(3, 8)), list(range(8, 11))], [0, 2, 7]),
    "multi-viewer": ([list(range(1, 6)), list(range(5, 11))], [0, 4]),
}


def inspect_sequence(expected, actual):
    """Independent display oracle: detect loss, duplication, extras and order."""
    expected = list(expected)
    actual = list(actual)
    counts = Counter(actual)
    known = set(expected)
    first_seen = list(dict.fromkeys(n for n in actual if n in known))
    return {
        "passed": actual == expected,
        "missing": [n for n in expected if n not in counts],
        "duplicates": [
            {"id": n, "positions": [i for i, x in enumerate(actual, 1) if x == n]}
            for n in dict.fromkeys(actual) if counts[n] > 1
        ],
        "unexpected": list(dict.fromkeys(n for n in actual if n not in known)),
        "out_of_order": first_seen != [n for n in expected if n in counts],
    }


@dataclass
class Viewer:
    sessions: list[list[int]] = field(default_factory=list)
    displayed: list[int] = field(default_factory=list)
    resumed_after: list[int] = field(default_factory=list)
    final_ack: int = 0
    seen: set[int] = field(default_factory=set)

    def evidence(self):
        received = [n for s in self.sessions for n in s]
        return {
            "sessions": self.sessions,
            "resumed_after": self.resumed_after,
            "displayed": self.displayed,
            "final_ack": self.final_ack,
            "raw_deliveries": len(received),
            "redeliveries": len(received) - len(set(received)),
            **inspect_sequence(EXPECTED, self.displayed),
        }


@dataclass
class Result:
    published: list[int] = field(default_factory=list)
    viewers: dict[str, Viewer] = field(default_factory=lambda: {"alice": Viewer()})
    timeline: list[str] = field(default_factory=list)
    scenario: str = ""
    deduplicate: bool = True
    drop_display: int | None = None
    isolation_checks: list[dict] = field(default_factory=list)

    @property
    def sessions(self):
        # Preserve the original single-viewer test/CLI API.
        return self.viewers["alice"].sessions

    @property
    def displayed(self):
        return self.viewers["alice"].displayed

    def viewer_evidence(self, name):
        viewer = self.viewers[name]
        expected_sessions, expected_resumes = TRANSPORT_EXPECTATIONS[
            "normal" if name == "bob" else self.scenario
        ]
        return {
            **viewer.evidence(),
            "expected_sessions": expected_sessions,
            "expected_resumed_after": expected_resumes,
            "transport_passed": (
                viewer.sessions == expected_sessions and
                viewer.resumed_after == expected_resumes and
                viewer.final_ack == EXPECTED[-1]
            ),
        }

    @property
    def protocol_passed(self):
        expected_viewers = {"alice", "bob"} if self.scenario == "multi-viewer" else {"alice"}
        return (
            self.published == list(EXPECTED) and
            set(self.viewers) == expected_viewers and
            all(self.viewer_evidence(name)["transport_passed"] for name in self.viewers) and
            len(self.isolation_checks) == int(self.scenario == "multi-viewer") and
            all(x["passed"] for x in self.isolation_checks)
        )

    @property
    def passed(self):
        return self.protocol_passed and all(
            v.evidence()["passed"] for v in self.viewers.values()
        )

    def matches_expectation(self, expected):
        if expected:
            return self.passed
        # A negative control must fail for the intended display defect, not
        # merely because another part of the protocol broke.
        if not self.protocol_passed or self.passed:
            return False
        if self.scenario == "lost-ack" and not self.deduplicate and self.drop_display is None:
            return self.displayed == [1, 2, 3, 4, 5, 5, 6, 7, 8, 9, 10]
        if self.scenario == "normal" and self.deduplicate and self.drop_display == 5:
            return self.displayed == [n for n in EXPECTED if n != 5]
        return False

    def as_dict(self):
        return {
            "scenario": self.scenario,
            "deduplicate": self.deduplicate,
            "drop_display": self.drop_display,
            "expected": list(EXPECTED),
            "published": self.published,
            "viewers": {name: self.viewer_evidence(name) for name in self.viewers},
            "protocol_passed": self.protocol_passed,
            "isolation_checks": self.isolation_checks,
            "timeline": self.timeline,
            "passed": self.passed,
        }

    def report(self):
        lines = [*self.timeline]
        for name, viewer in self.viewers.items():
            if len(self.viewers) > 1:
                lines.append(f"观众 {name}")
            info = viewer.evidence()
            lines.append(f"期望 {len(EXPECTED)} 条，实际显示 {len(viewer.displayed)} 条")
            for msg in info["missing"]:
                lines.append(f"缺少弹幕 {msg:02}")
            for item in info["duplicates"]:
                lines.append(f"弹幕 {item['id']:02} 重复，位置 " +
                             "、".join(map(str, item["positions"])))
            if info["unexpected"]:
                lines.append(f"额外消息 {info['unexpected']}")
            if info["out_of_order"]:
                lines.append("显示顺序异常")
            lines.extend([
                f"发布顺序 {self.published}", f"显示顺序 {viewer.displayed}",
                f"收到 {info['raw_deliveries']} 次，重投 {info['redeliveries']} 次，最终 ACK {viewer.final_ack:02}",
            ])
        lines.append("PASS" if self.passed else "FAIL")
        return "\n".join(lines)


class Room:
    """One publisher, independent in-memory ACKs, one active socket per viewer."""

    def __init__(self, result):
        self.result = result
        self.acks = dict.fromkeys(result.viewers, 0)
        self.active = set()
        self.disconnected = {name: asyncio.Event() for name in self.acks}
        self.changed = asyncio.Condition()

    async def publish_through(self, end):
        async with self.changed:
            self.result.published.extend(
                range(len(self.result.published) + 1, end + 1)
            )
            self.changed.notify_all()

    async def await_ack(self, name, value):
        async with self.changed:
            await self.changed.wait_for(lambda: self.acks[name] >= value)

    async def handler(self, ws):
        name = None
        try:
            hello = await ws.recv()
            if not isinstance(hello, str) or not hello.startswith("HELLO "):
                await ws.close(1008, "expected viewer")
                return
            candidate = hello[6:]
            if candidate not in self.acks or candidate in self.active:
                await ws.close(1008, "unknown or already connected viewer")
                return
            name = candidate
            self.active.add(name)
            self.disconnected[name].clear()
            cursor = self.acks[name]
            await ws.send(f"READY {cursor}")
            async for command in ws:
                if command == "NEXT" and cursor == self.acks[name]:
                    # Bound waiting even if a broken client or publisher
                    # disappears, so server shutdown cannot hang indefinitely.
                    async with asyncio.timeout(5), self.changed:
                        await self.changed.wait_for(
                            lambda: cursor < len(self.result.published) or
                            cursor == EXPECTED[-1]
                        )
                        if cursor == EXPECTED[-1]:
                            number = None
                        else:
                            cursor += 1
                            number = self.result.published[cursor - 1]
                    if number is None:
                        await ws.send("END")
                        return
                    await ws.send(str(number))
                elif command == f"ACK {cursor}" and cursor == self.acks[name] + 1:
                    async with self.changed:
                        self.acks[name] = cursor
                        self.changed.notify_all()
                    await ws.send("OK")
                else:
                    await ws.close(1008, "invalid sequence")
                    return
        except ConnectionClosed:
            pass
        except TimeoutError:
            await ws.close(1011, "publication timeout")
        finally:
            if name is not None:
                self.active.discard(name)
                self.disconnected[name].set()


async def experiment(scenario, *, deduplicate=True, drop_display=None):
    if scenario not in SCENARIOS:
        raise ValueError(scenario)
    if drop_display is not None and drop_display not in EXPECTED:
        raise ValueError("drop_display must be a published ID")
    result = Result(scenario=scenario, deduplicate=deduplicate,
                    drop_display=drop_display)
    if scenario == "multi-viewer":
        result.viewers["bob"] = Viewer()
    room = Room(result)
    cuts = SCENARIOS[scenario]

    async def watch(uri, name, cut=None, publish_after_ready=None):
        viewer = result.viewers[name]
        received = []
        async with connect(uri, proxy=None) as ws:
            await ws.send(f"HELLO {name}")
            ready = await ws.recv()
            if not ready.startswith("READY "):
                raise ValueError("missing resume handshake")
            resume = int(ready[6:])
            viewer.resumed_after.append(resume)
            viewer.sessions.append(received)
            result.timeline.append(
                f"{name} 连接 {len(viewer.sessions)}：从已确认编号 {resume:02} 恢复"
            )
            if publish_after_ready is not None:
                await room.publish_through(publish_after_ready)
            while True:
                await ws.send("NEXT")
                frame = await ws.recv()
                if frame == "END":
                    return
                msg = int(frame)
                received.append(msg)
                # Fault injection affects Alice's display only. The transport
                # still acknowledges the dropped message, exposing the oracle.
                if name == "alice" and msg == drop_display:
                    result.timeline.append(f"{name} 注入显示丢失 {msg:02}（仍发送 ACK）")
                elif msg not in viewer.seen or (name == "alice" and not deduplicate):
                    viewer.displayed.append(msg)
                else:
                    result.timeline.append(f"{name} 客户端过滤重复投递 {msg:02}")
                viewer.seen.add(msg)
                at_cut = cut is not None and msg == cut[0]
                if at_cut and cut[1]:
                    result.timeline.append(f"{name} {msg:02} 已显示，发送 ACK 前断线")
                    ws.transport.abort()
                    return
                await ws.send(f"ACK {msg}")
                if await ws.recv() != "OK":
                    raise ValueError("missing acknowledgement receipt")
                if at_cut:
                    result.timeline.append(f"{name} {msg:02} 已确认，随后断线")
                    ws.transport.abort()
                    return

    # Protocol events, not guessed sleeps, arrange every fault. The timeout is
    # a global safety bound. All I/O is on an ephemeral loopback port.
    async with asyncio.timeout(10), serve(room.handler, "127.0.0.1", 0) as server:
        uri = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        await room.publish_through(cuts[0][0] if cuts else EXPECTED[-1])
        async with asyncio.TaskGroup() as group:
            if "bob" in result.viewers:
                group.create_task(watch(uri, "bob"), name="bob-online")
            for index, cut in enumerate(cuts):
                await watch(uri, "alice", cut,
                            publish_after_ready=cut[0] if index else None)
                await room.disconnected["alice"].wait()
                before = room.acks["alice"]
                end = min(cut[0] + 2, EXPECTED[-1])
                await room.publish_through(end)
                result.timeline.append(f"alice 离线期间发布 {cut[0]+1:02}、{end:02}")
                if "bob" in result.viewers:
                    await room.await_ack("bob", end)
                    isolation = {
                        "alice_before": before,
                        "alice_after": room.acks["alice"],
                        "bob_ack": room.acks["bob"],
                        "alice_offline": "alice" not in room.active,
                    }
                    isolation["passed"] = (
                        isolation["alice_offline"] and
                        isolation["alice_after"] == before and
                        isolation["bob_ack"] == end and
                        before == cut[0] - int(cut[1])
                    )
                    result.isolation_checks.append(isolation)
                    result.timeline.append(
                        f"bob 已确认 {end:02}，alice 仍停在 {before:02}"
                    )
            await watch(uri, "alice", publish_after_ready=EXPECTED[-1] if cuts else None)
        for name, viewer in result.viewers.items():
            viewer.final_ack = room.acks[name]
    return result


async def suite():
    """Positive scenarios and two intentional faulty-client controls."""
    runs = []
    for scenario in SCENARIOS:
        runs.append((await experiment(scenario), True))
    runs.append((await experiment("lost-ack", deduplicate=False), False))
    runs.append((await experiment("normal", drop_display=5), False))
    return runs


def main():
    from reporting import write_reports
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=[*SCENARIOS, "suite"])
    parser.add_argument("--no-dedup", action="store_true", help="关闭 Alice 去重（注入缺陷）")
    parser.add_argument("--drop-display", type=int, choices=EXPECTED,
                        help="注入 Alice 的显示丢失，仍 ACK")
    parser.add_argument("--report", type=Path, help="写入 JSON 证据")
    parser.add_argument("--html", type=Path, help="写入离线 HTML 报告")
    args = parser.parse_args()
    if args.scenario == "suite":
        if args.no_dedup or args.drop_display is not None:
            parser.error("suite already includes intentional negative controls")
        runs = asyncio.run(suite())
        for result, expected in runs:
            print(result.scenario, "实际", "PASS" if result.passed else "FAIL",
                  "预期", "PASS" if expected else "FAIL")
        matched = sum(r.matches_expectation(e) for r, e in runs)
        passed = matched == len(runs)
        print(f"场景 {matched}/{len(runs)} 符合预期")
    else:
        result = asyncio.run(experiment(args.scenario, deduplicate=not args.no_dedup,
                                        drop_display=args.drop_display))
        runs = [(result, True)]  # single scenario expects display consistency
        print(result.report())
        passed = result.passed
    write_reports(runs, args.report, args.html)
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
