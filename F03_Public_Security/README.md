# F03 护学让行独立项目

本项目只包含 F03 护学让行场景，拥有独立的 `src`、`scripts`、`config`、`tests` 和运行数据目录。

前端对接文档：`docs/F03接口说明.md`、`../docs/RTSP历史记录接口说明.md`

启动：

```bash
cd /opt/Public_Security/F03_Public_Security
bash start.sh bg
```

访问：`http://<板IP>:18103/`

停止：

```bash
bash start.sh stop
```

配置：`config/site.yaml`，只需修改本项目的 RTSP 地址、区域和参数。

模型接口：

```bash
curl "http://127.0.0.1:18103/api/models?camera_id=cam-f03"
```

F03 已实现：

- 工作日、节假日、临时教学日和放学警示时段；
- 1 人候行 2 秒普通过街需求；
- 5 人候行 3 秒升级需求；
- 行人候行/进入/占用/离开状态与过街批次；
- 多车道、停止线和冲突区关联的疑似未让行；
- 遮挡、低置信度、轨迹抖动、排队、相位不明和人工接管复核标记；
- 相位快照、事件时间轴、视频证据；
- 放学黄闪模式需求和时段结束恢复；
- 人工过街请求和人工接管接口。

多车道配置要求同一车道的 `vehicle_lane`、`stop_line`、`conflict`
区域使用相同 `attrs.lane_id`。学校日历在 `scenarios[].params.calendar` 配置：

```yaml
calendar:
  timezone: Asia/Shanghai
  workdays: [1, 2, 3, 4, 5]
  holidays: ["2027-01-01"]
  temporary_school_days: ["2026-12-12"]
  periods:
    - {name: school_open, start: "07:00", end: "18:00", crossing: true}
    - {name: dismissal, start: "16:30", end: "18:00",
       crossing: true, warning: true}
```

人工接口：

```bash
curl -X POST "http://127.0.0.1:18103/api/f03/manual-crossing" \
  -H "Content-Type: application/json" \
  -d '{"action":"request","operator":"值守员","ttl_s":15}'

curl -X POST "http://127.0.0.1:18103/api/f03/takeover" \
  -H "Content-Type: application/json" \
  -d '{"active":true,"operator":"值守员"}'

curl "http://127.0.0.1:18103/api/f03/status?camera_id=cam-f03"
```

## 视频源与离线视频

`/api/sources` 返回当前保存并生效的配置值，不一定是视频原始参数。离线视频推荐默认
`704×576 / 10fps`；`width/height` 同时为 `0` 表示保持原分辨率，大于 `0` 表示缩放。
两者必须同时为 `0` 或同时大于 `0`，`fps` 范围为 1..30，否则保存失败并返回
`400 E_BAD_REQUEST`。RTSP 建议子码流 `Channels/102` 分析、主码流 `Channels/101` 录像。

离线视频超过 `704px` 时自动生成同名 `.playback.mp4` 播放代理并缓存复用，预览与检测独立调度，避免高分辨率解码拖慢实时画面。主动断开视频源会清空候行/占用计数并撤销当前过街与黄闪需求。
