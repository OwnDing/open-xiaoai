# 小爱音箱英语陪练播放断续、破音排查

2026-12-18，Windows mini PC 的 Docker 网关。小爱启用 Edge 双语朗读后，英语练习播放不流畅，伴有破音。修复网关发包节拍并部署后，用户在小爱音箱上复听，反馈“破音的问题好很多了”。**实机听感明显改善，仍需留意长句和网络波动时是否复发。**

## 为什么首包很快，播到后面却断续

小爱平时用原生音色。开启 `STUDY_XIAOMI_AUDIO=1` 后，英语陪练会临时切换到 `server_audio`，由网关合成并逐帧发送 Opus。首包耗时只反映起播前的等待。要让整句连贯，网关还得持续跟上音箱消耗音频的速度。

当晚 22:32–22:33 的 7 轮练习均发出了 Opus，期间有一次 Edge 连接重试。桥接统计显示，容器计时每过 10 秒就收到约 11.1 秒的上行音频样本。上行计数提示计时有偏差，不能直接说明下行丢包。

随后对同一段等待独立计时，容器的 `time.monotonic()` 经过 12.001 秒，Linux 的 `CLOCK_MONOTONIC_RAW` 经过 13.335 秒，Windows 主机约 13.55 秒（含进程启动）。此前网关用同一个偏慢的时钟安排发包和测量间隔，日志里的 60 毫秒看起来正常，实际却约为 66.7 毫秒。

每帧只够播放 60 毫秒。即使起播时先发 4 帧，按首帧到达就开播估算，额外的 180 毫秒余量也会在几秒内耗尽。这能解释连续播放时的断续。没有采集音箱输出或取得 ALSA 缓冲欠载计数，无法据此认定每一次破音的原因。

## 修复及对照结果

提交 `185f60f` 在[网关会话](../deploy/voice-gateway/gateway/session.py)中仅为原生设备临时播放双语音频的路径启用 [PlaybackPacer](../deploy/voice-gateway/gateway/multilingual.py)。按每帧的绝对发送时间调度，优先用原始单调时钟，不支持时回退到 `time.monotonic()`。长停顿后只补回起播所需的余量，限制连续补包的速度。系统时钟、采样率、音量、音高和其他场景的音色均未改动。

在 mini PC 上用真实 Edge 合成相同的两组提示，由模拟接收端解码。下表的间隔为起播 4 帧之后的平均值，箭头从修复前指向修复后。

| 触发语 | 总帧数 | 平均间隔 | 迟到帧数 | 末帧迟到时间 |
| --- | ---: | ---: | ---: | ---: |
| 学英语 | 126 | 66.68 → 59.81 毫秒 | 98 → 0 | 652 → 0 毫秒 |
| 提示 | 106 | 66.13 → 59.78 毫秒 | 77 → 0 | 452 → 0 毫秒 |

模拟接收端以首帧到达为起点，每 60 毫秒消费一帧。第 `i` 帧从 0 开始计数，迟到时间为 `max(0, 到达时间[i] - 到达时间[0] - i × 60 毫秒)`。两段解码峰值在修复前后分别保持在满量程的 55% 和 65% 左右，未见数字削波。该对照没有覆盖实际 Wi-Fi 下行和音箱播放，零迟到仅适用于这两次模拟复测。

## 再次出现时怎么查

1. 记下发生时间、触发语、是否仅英语陪练受影响，以及是开头等待久还是播放中断续。无需录音。在 mini PC 的 PowerShell 中只读查看对应时间段的网关日志。

   ```powershell
   docker logs --since 15m voice-gateway 2>&1 | Select-String 'activity first Opus|activity playback|EdgeStream failed|Activity output failed'
   ```

2. 起播慢时对照 `activity first Opus` 和 Edge 重试记录。播放中断续时先排除主动打断（`aborted=True`），再看 `activity playback` 的帧数、最大发送间隔 `max_gap_ms` 和重新建立缓冲的次数 `rebuffers`。这些是网关发送侧数据，无法直接反映音箱剩余缓冲。单次最大间隔也无法判断整句是否逐渐落后。
3. 若长句更容易出问题，在支持 `CLOCK_MONOTONIC_RAW` 的 Linux 容器中比较两个时钟的经过时间。输出单位为秒，第一项为普通单调时钟，第二项为原始单调时钟。若持续明显偏离，再用主机独立计时核对。不要按这次偏差写死补偿比例，时钟偏差可能变化。

   ```powershell
   docker exec voice-gateway python -c "import time; raw=lambda: time.clock_gettime(time.CLOCK_MONOTONIC_RAW); a=time.monotonic(); b=raw(); time.sleep(12); print(time.monotonic()-a, raw()-b)"
   ```

4. 若发送节拍正常仍有破音，继续检查桥接接收间隔、Wi-Fi 抖动及音箱播放缓冲。复测时分别听短提示和连续长句，并确认普通家庭对话仍使用原生音色。

修改调度逻辑后，在项目根目录运行[离线回归测试](../deploy/voice-gateway/tests/test_playback_pacing.py)，覆盖时钟快慢、长停顿补包和时钟回退。

```bash
cd deploy/voice-gateway
python3 -m unittest discover -s tests -p 'test_playback_pacing.py' -v
```
