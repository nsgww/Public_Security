# F01 人员聚集独立项目

本项目只包含 F01 人员聚集场景，拥有独立的 `src`、`scripts`、`config`、`tests` 和运行数据目录。

前端对接文档：`docs/F01接口说明.md`

启动：

```bash
cd /opt/Public_Security/F01_Public_Security
bash start.sh bg
```

访问：`http://<板IP>:18101/`

停止：

```bash
bash start.sh stop
```

配置：`config/site.yaml`，只需修改本项目的 RTSP 地址、区域和参数。

默认配置包含两个独立监测区、一个入口候场排队区和一个边缘排除区。
每个监测区/排队区独立产生事件；`active_windows` 控制启用时段，
`area_m2` 用于估算密度，`overlap_group` 用于提示多路画面重复计数风险。
F01 预览快照会对人员头部做模糊处理，健康接口在画面冻结时返回 `frozen=true`。

验收统计：

```bash
python3 scripts/export_events.py --db data/events.db --output events.csv
python3 scripts/f01_acceptance.py --events events.csv --truth truth.csv
```

模型接口：

```bash
curl "http://127.0.0.1:18101/api/models?camera_id=cam-f01"
```

检测框显示接口：

```bash
# 原始低延迟预览
curl "http://127.0.0.1:18101/api/preview/stream?camera_id=cam-f01&overlay=0"

# 带检测框预览
curl "http://127.0.0.1:18101/api/preview/stream?camera_id=cam-f01&overlay=1"

# 只获取结构化检测结果
curl "http://127.0.0.1:18101/api/detections?camera_id=cam-f01"
```

`overlay=1` 仅在存在消费者时生成叠加帧，断开后自动停止。
