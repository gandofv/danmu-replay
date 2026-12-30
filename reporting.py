"""Portable, sanitized reports for local synthetic replay runs."""
from html import escape
import json
from pathlib import Path
from string import Template

LABELS = {
    "normal": "全程在线",
    "offline": "确认后断线",
    "lost-ack": "ACK 丢失重连",
    "repeated": "连续多次重连",
    "multi-viewer": "多观众隔离",
}


def payload(runs):
    records = []
    for result, expected in runs:
        record = result.as_dict()
        record["expected_pass"] = expected
        record["matches_expectation"] = result.matches_expectation(expected)
        records.append(record)
    return {
        "schema_version": 1,
        "scope": "local synthetic WebSocket; in-memory ACK; not a load test",
        "total": len(records),
        "matched": sum(r["matches_expectation"] for r in records),
        "runs": records,
    }


def esc(value):
    return escape(str(value), quote=True)


def badge(label, kind):
    return f'<span class="badge {kind}">{esc(label)}</span>'


def tokens(values, kind="", marked=None, extra=None):
    marked = marked or set()
    extra = extra or set()
    parts = []
    for value in values:
        style = "extra" if value in extra else "duplicate" if value in marked else kind
        parts.append(f'<span class="token {style}">{esc(f"{value:02}")}</span>')
    return '<div class="sequence">' + "".join(parts or ['<span class="muted">无</span>']) + "</div>"


def expected_tokens(values, missing):
    return '<div class="sequence">' + "".join(
        f'<span class="token {"missing" if n in missing else ""}">{esc(f"{n:02}")}</span>'
        for n in values
    ) + "</div>"


def diagnostics(v):
    issues = []
    if v["missing"]:
        issues.append("缺少消息 " + "、".join(f"{n:02}" for n in v["missing"]))
    for item in v["duplicates"]:
        positions = "、".join(str(n) for n in item["positions"])
        issues.append(f"弹幕 {item['id']:02} 重复显示（位置 {positions}）")
    if v["unexpected"]:
        issues.append(f"出现额外消息 {v['unexpected']}")
    if v["out_of_order"]:
        issues.append("消息显示顺序与预期不一致")
    return issues


def viewer_panel(name, v, expected, controlled):
    duplicates = {x["id"] for x in v["duplicates"]}
    issues = diagnostics(v)
    style = "success" if v["passed"] else "control" if controlled else "failure"
    label = "显示一致" if v["passed"] else "检测到预设异常" if controlled else "显示不一致"
    noteclass = "defect" if issues and controlled else "bad" if issues else ""
    if issues:
        note = '<ul class="defect-list">' + "".join(f"<li>{esc(x)}</li>" for x in issues) + "</ul>"
    else:
        note = "最终显示与固定发布序列完全一致；无缺失、重复、额外或乱序。"
    sessions = []
    for i, session in enumerate(v["sessions"]):
        resume = v["resumed_after"][i] if i < len(v["resumed_after"]) else "?"
        exp = v["expected_resumed_after"][i] if i < len(v["expected_resumed_after"]) else "?"
        resume_ok = resume == exp
        sessions.append(f"""
        <div class="session"><div class="seq-label">连接 {i+1}
        <span>恢复游标 {esc(resume)}（预期 {esc(exp)}）</span><span class="small-tag">{"一致" if resume_ok else "不一致"}</span></div>
        {tokens(session)}</div>""")
    return f"""
    <div class="viewer"><div class="viewer-head"><div class="viewer-name"><div class="avatar">{esc(name[:1].upper())}</div><h4>{esc(name)}</h4></div>{badge(label,style)}</div>
    <div class="mini-metrics">
      <div><b>{v["raw_deliveries"]}</b><small>原始接收</small></div>
      <div><b>{v["redeliveries"]}</b><small>重投次数</small></div>
      <div><b>{len(v["displayed"])}</b><small>最终显示</small></div>
      <div><b>{v["final_ack"]:02}</b><small>最终 ACK</small></div>
    </div>
    <div class="sequence-block"><div class="seq-label">预期显示 <span>Expected sequence</span></div>{expected_tokens(expected, set(v["missing"]))}</div>
    <div class="sequence-block"><div class="seq-label">实际显示 <span>Observed sequence</span></div>{tokens(v["displayed"],"show", duplicates,set(v["unexpected"]))}</div>
    <div class="evidence-note {noteclass}"><b>{"显示诊断" if issues else "一致性确认"}</b>{note}</div>
    <details><summary>连接级接收记录 · {len(v["sessions"])} 次连接 · 协议 {"PASS" if v["transport_passed"] else "FAIL"}</summary>{"".join(sessions)}</details>
    </div>"""


def render(data):
    runs = data["runs"]
    total = data["total"]
    matched = data["matched"]
    positives = [r for r in runs if r["expected_pass"]]
    controls = [r for r in runs if not r["expected_pass"]]
    positives_matched = sum(r["matches_expectation"] for r in positives)
    controls_matched = sum(r["matches_expectation"] for r in controls)
    unexpected = total - matched
    protocol = sum(r["protocol_passed"] for r in runs)

    def metric(label, value, denom, foot, kind=""):
        return f'<div class="metric {kind}"><div class="metric-label">{esc(label)}</div><div class="metric-value">{value}<span class="denom">{"/"+str(denom) if denom is not None else ""}</span></div><div class="metric-foot">{esc(foot)}</div></div>'

    metrics = "".join([
        metric("符合预期 · Expected", matched, total, "正常结果 + 预设缺陷检出", "accent" if not unexpected else "warn"),
        metric("正常场景 · Positive", positives_matched, len(positives), "协议与显示一致性"),
        metric("负向对照 · Negative", controls_matched, len(controls), "仅预设缺陷命中才通过"),
        metric("未预期异常 · Unexpected", unexpected, None, f"协议正确 {protocol}/{total}", "warn" if unexpected else ""),
    ])
    groups = ((positives_matched, "good", "#249b77", "正常通过"),
              (controls_matched, "negative", "#d1a03e", "预期缺陷检出"),
              (unexpected, "bad", "#d65a58", "未预期异常"))
    bar = "".join(f'<span class="seg {kind}" style="width:{n/max(total,1)*100:.4f}%"></span>'
                  for n, kind, _, _ in groups if n)
    bar_label = "，".join(f"{label} {n}" for n, _, _, label in groups)
    legend = "".join(f'<span><i style="background:{color}"></i>{label} <b>{n}</b></span>'
                     for n, _, color, label in groups)

    rows, details = [], []
    for i, record in enumerate(runs, 1):
        case_id = f"DR-{i:02}"
        anchor = f"case-{i}"
        scenario = record["scenario"]
        title = LABELS.get(scenario, scenario)
        flags = []
        if not record["deduplicate"]:
            flags.append("关闭去重")
        if record["drop_display"] is not None:
            flags.append(f'丢弃显示 {record["drop_display"]:02}')
        flag = " · ".join(flags) or "正常客户端"
        is_control = not record["expected_pass"]
        controlled = is_control and record["matches_expectation"]
        kind = "control" if controlled else "success" if record["matches_expectation"] else "failure"
        verdict = "预期缺陷检出" if controlled else "通过" if record["matches_expectation"] else "未预期异常"
        proto_kind = "success" if record["protocol_passed"] else "failure"
        proto = "PASS" if record["protocol_passed"] else "FAIL"
        expected = "PASS" if record["expected_pass"] else "FAIL"
        actual = "PASS" if record["passed"] else "FAIL"
        actual_css = "negative" if controlled else "" if record["passed"] else "bad"
        attrs = f'data-case="{i}" data-group="{"control" if is_control else "normal"}" data-matched="{str(record["matches_expectation"]).lower()}"'
        rows.append(f"""
        <tr {attrs}><td class="case-id">{case_id}</td><td><span class="case-title">{esc(title)}</span><span class="case-code mono">{esc(scenario)} · {esc(flag)}</span></td>
        <td>{badge("负向" if is_control else "正常","control" if is_control else "neutral")}</td>
        <td>{badge(proto,proto_kind)}</td><td class="mono">{expected}</td><td class="status-text {actual_css} mono">{actual}</td><td>{badge(verdict,kind)}</td><td><a class="detail-link" href="#{anchor}">查看详情 ↗</a></td></tr>""")
        viewers = "".join(viewer_panel(name, v, record["expected"], controlled)
                          for name, v in record["viewers"].items())
        isolation = ""
        for x in record["isolation_checks"]:
            isolation += f"""
            <div class="isolation"><div class="row"><b>多观众隔离证据</b> {badge("通过" if x["passed"] else "失败","success" if x["passed"] else "failure")}</div>
            <div class="isolation-grid"><div><small>alice 离线前 ACK</small><b>{x["alice_before"]:02}</b></div><div><small>bob 在线确认到</small><b>{x["bob_ack"]:02}</b></div><div><small>alice 离线后 ACK</small><b>{x["alice_after"]:02}</b></div></div>
            <p class="muted" style="margin-top:8px">Alice 仍离线：{"是" if x["alice_offline"] else "否"} · Bob 的 ACK 不影响 Alice 的恢复游标</p></div>"""
        timeline = "".join(f'<li><span class="event-num">{n:02}</span>{esc(event)}</li>'
                           for n, event in enumerate(record["timeline"], 1))
        details.append(f"""
        <article class="case-card" id="{anchor}" {attrs}><div class="case-head"><div><div class="eyebrow">{case_id}　·　{esc(scenario)}</div><div class="case-title-line"><h3>{esc(title)}</h3>{badge("负向对照" if is_control else "正常场景","control" if is_control else "neutral")}</div><p class="case-sub">{esc(flag)} · {len(record["viewers"])} 位观众</p></div>{badge(verdict,kind)}</div>
        <div class="case-body"><div class="case-meta"><b>发布序列</b>{tokens(record["published"])}</div><div class="viewers">{viewers}</div>{isolation}
        <details><summary>协议事件时间线 · {len(record["timeline"])} 条事件</summary><ol class="timeline">{timeline}</ol></details></div></article>""")

    template = Template(Path(__file__).with_name("report_template.html").read_text(encoding="utf-8"))
    return template.substitute(
        schema=esc(data["schema_version"]),
        hero_status=badge("ALL EXPECTATIONS MATCHED" if not unexpected and total else "CHECK RESULTS",
                          "success" if not unexpected and total else "failure"),
        metrics=metrics, bar=bar, bar_label=esc(bar_label), legend=legend,
        rows="".join(rows), details="".join(details), scope=esc(data["scope"]),
    )


def write_reports(runs, json_path=None, html_path=None):
    data = payload(runs)
    for path, content in (
        (json_path, json.dumps(data, ensure_ascii=False, indent=2) + "\n"),
        (html_path, render(data) if html_path else ""),
    ):
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
