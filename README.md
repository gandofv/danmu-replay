# DanmuReplay · 弹幕重连测试器

观众已经看到了第 05 条弹幕，确认消息却没发出去。这时断线重连，第 05 条会显示几次？

一个可离线运行的 WebSocket 消息一致性实验。Python 在本机随机端口启动真实 WebSocket 服务，以协议事件控制断点，不依赖猜测网络延迟。每位观众拥有独立 ACK 游标，客户端按消息编号去重；测试同时验证每次连接的实际接收序列与最终显示序列。

## 场景

| 场景 | 触发条件 | 预期 |
| --- | --- | --- |
| normal | 全程在线 | 1–10 顺序显示 |
| offline | 05 已 ACK 后断线 | 从 06 恢复 |
| lost-ack | 05 已显示、ACK 未发出 | 从 05 重投，客户端只显示一次 |
| repeated | 03 ACK 丢失、07 ACK 后再断线 | 从 03、08 分别恢复 |
| multi-viewer | Alice 05 ACK 未发出；Bob 持续在线 | Bob 确认到 07 时 Alice 的 ACK 仍为 04 |
| lost-ack --no-dedup | 故意关闭 Alice 去重 | 05 重复显示，测试失败 |
| normal --drop-display 5 | 故意丢弃第 05 条显示，仍发送 ACK | 接收与 ACK 正常，显示丢失，测试失败 |

连续重连与多观众场景会在旧连接确认关闭后发布两条消息。多观众实验使用同一房间的两个真实并发连接，Bob 在 Alice 离线时继续收消息。没有实际直播平台或真实用户数据。

## 本地运行

Python 3.11+，首次安装依赖后即可离线运行：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
python replay.py repeated
python replay.py multi-viewer
```

一次运行 5 个正常场景与 2 个故意失败的负向对照，生成便于浏览的 HTML 报告和机器可读 JSON：

```bash
python replay.py suite --report reports/replay.json --html reports/replay.html
```

打开 `reports/replay.html` 查看质量概览、正常场景与负向对照分布、可筛选的场景矩阵，以及每位观众的恢复游标、收发序列、重复/缺失/额外/乱序诊断和协议时间线。报告可离线打开并支持浏览器打印或保存 PDF。正常场景必须通过；负向对照必须在协议正确的前提下精确出现预设缺陷，7/7 符合预期才会以 0 退出。单独执行缺陷场景仍以 1 退出，例如：

```bash
python replay.py lost-ack --no-dedup
python replay.py normal --drop-display 5
```

可选浏览器回归（不影响运行依赖）：安装 Playwright 与 Chromium 后执行 `python scripts/smoke_report.py reports/replay.html`，验证矩阵筛选、详情锚点、序列标色、移动端布局及打印视图。可通过 CHROME 指定浏览器路径。

## 原始单观众示例

以下两张图来自早期版本的实际运行输出，仍可用相同命令复现同一断点和显示结果（新版时间线新增观众标识、游标及重投统计）。

**开启去重**：服务端重投 05，但最终按顺序显示 10 条弹幕。

![开启去重的运行输出](docs/images/dedup.png)

**关闭去重**：05 在第 5、6 位重复出现，测试器报告实际显示 11 条。

![关闭去重的失败输出](docs/images/duplicate.png)

## 设计边界

- `HELLO viewer` 握手读取独立 ACK；`NEXT` 读取下一条，`ACK n` 逐条确认。拒绝重复绑定同一观众和不合法 ACK。
- 固定发布编号 1–10，独立 oracle 比较协议恢复序列、各观众显示序列、ACK 和多观众隔离证据；负向对照不会因无关故障而误判成功。
- GitHub Actions 在 push/PR 时执行 pytest 和完整套件，生成并保存 JSON/HTML 报告。无需外部账号、网络服务或密钥。
- 仅验证模拟直播间中的同进程重连、顺序与显示，不提供真正直播服务；不覆盖浏览器渲染、鉴权、进程重启、数据持久化、跨主机重放或多观众负载。
