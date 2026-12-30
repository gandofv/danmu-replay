import asyncio

from replay import experiment


def run(scenario):
    result = asyncio.run(experiment(scenario))
    assert result.published == list(range(1, 11))
    assert result.displayed == result.published, result.report()
    return result


def test_uninterrupted_delivery():
    assert run("normal").sessions == [list(range(1, 11))]


def test_messages_published_while_offline_are_replayed():
    assert run("offline").sessions == [list(range(1, 6)), list(range(6, 11))]


def test_unacknowledged_message_is_redelivered_but_displayed_once():
    assert run("lost-ack").sessions == [list(range(1, 6)), list(range(5, 11))]
    broken = asyncio.run(experiment("lost-ack", deduplicate=False))
    assert broken.displayed == [1, 2, 3, 4, 5, 5, 6, 7, 8, 9, 10]
    assert "弹幕 05 重复，位置 5、6" in broken.report()


def test_repeated_disconnects_resume_exactly_from_each_ack():
    result = run("repeated")
    assert result.sessions == [[1, 2, 3], [3, 4, 5, 6, 7], [8, 9, 10]]
    assert result.viewers["alice"].resumed_after == [0, 2, 7]
    assert result.viewers["alice"].evidence()["redeliveries"] == 1
    assert result.protocol_passed


def test_multi_viewer_independent_ack_and_replay():
    result = run("multi-viewer")
    assert set(result.viewers) == {"alice", "bob"}
    assert result.viewers["bob"].sessions == [list(range(1, 11))]
    assert result.viewers["bob"].displayed == list(range(1, 11))
    assert result.viewers["alice"].resumed_after == [0, 4]
    assert result.isolation_checks == [{
        "alice_before": 4, "alice_after": 4, "bob_ack": 7,
        "alice_offline": True, "passed": True,
    }]
    assert result.protocol_passed


def test_missing_display_detected_even_when_all_messages_acknowledged():
    result = asyncio.run(experiment("normal", drop_display=5))
    info = result.as_dict()["viewers"]["alice"]
    assert result.protocol_passed and not result.passed
    assert info["final_ack"] == 10 and info["raw_deliveries"] == 10
    assert info["missing"] == [5]
    assert not info["duplicates"] and not info["out_of_order"]
    assert "缺少弹幕 05" in result.report()
    assert result.matches_expectation(False)


def test_oracle_detects_unexpected_out_of_order_and_duplicate():
    from replay import inspect_sequence
    info = inspect_sequence([1, 2, 3, 4], [3, 1, 1, 9, 4])
    assert not info["passed"]
    assert info["missing"] == [2]
    assert info["duplicates"] == [{"id": 1, "positions": [2, 3]}]
    assert info["unexpected"] == [9]
    assert info["out_of_order"]


def test_negative_control_cannot_pass_on_unrelated_protocol_error():
    result = asyncio.run(experiment("lost-ack", deduplicate=False))
    assert result.matches_expectation(False)
    result.viewers["alice"].resumed_after[1] = 6
    assert not result.protocol_passed
    assert not result.matches_expectation(False)


def test_suite_json_and_html(tmp_path):
    import json
    from replay import suite
    from reporting import write_reports
    runs = asyncio.run(suite())
    path, html = tmp_path / "report.json", tmp_path / "report.html"
    write_reports(runs, path, html)
    data = json.loads(path.read_text())
    assert (data["matched"], data["total"]) == (7, 7)
    assert sum(r["passed"] for r in data["runs"]) == 5
    assert all(r["protocol_passed"] for r in data["runs"])
    assert "7/7" in html.read_text() and "multi-viewer" in html.read_text()


def test_protocol_rejects_duplicate_viewer_and_invalid_ack():
    import pytest
    from replay import Result, Room
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve
    from websockets.exceptions import ConnectionClosedError

    async def check():
        room = Room(Result(scenario="normal"))
        await room.publish_through(10)
        async with asyncio.timeout(5), serve(room.handler, "127.0.0.1", 0) as server:
            uri = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            async with connect(uri, proxy=None) as first:
                await first.send("HELLO alice")
                assert await first.recv() == "READY 0"
                async with connect(uri, proxy=None) as duplicate:
                    await duplicate.send("HELLO alice")
                    with pytest.raises(ConnectionClosedError) as e:
                        await duplicate.recv()
                    assert e.value.rcvd.code == 1008
                assert room.active == {"alice"}
                await first.send("ACK 2")
                with pytest.raises(ConnectionClosedError) as e:
                    await first.recv()
                assert e.value.rcvd.code == 1008
            await room.disconnected["alice"].wait()
            assert room.acks["alice"] == 0
            async with connect(uri, proxy=None) as resumed:
                await resumed.send("HELLO alice")
                assert await resumed.recv() == "READY 0"
                await resumed.send("NEXT")
                assert await resumed.recv() == "1"
                await resumed.send("ACK 1")
                assert await resumed.recv() == "OK"
                assert room.acks["alice"] == 1

    asyncio.run(check())


def test_report_renders_unexpected_failure_and_preserves_safe_text():
    from reporting import payload, render
    result = asyncio.run(experiment("normal", drop_display=5))
    result.timeline.append('<script>alert("unsafe")</script>')
    data = payload([(result, True)])
    html = render(data)
    assert data["matched"] == 0
    assert "CHECK RESULTS" in html and "未预期异常" in html
    assert 'data-matched="false"' in html
    assert "&lt;script&gt;alert" in html and '<script>alert("unsafe")</script>' not in html
    assert 'class="token missing">05' in html
