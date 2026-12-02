# K3 Pico 公共安全边缘识别与控制设备（一期 Demo）

基于《K3公安场景一期试点开发需求-V2》的可演示 Demo 工程。
运行目标：SpacemiT K3 Pico（riscv64，Bianbu OS），项目目录 `/opt/Public_Security`。

## 文档导航

| 文档 | 内容 |
| --- | --- |
| `docs/00-需求理解.md` | 需求确认、一期范围、验收指标、待确认清单 |
| `docs/01-总体设计.md` | 架构、模块职责与边界、四个闭环、技术选型 |
| `docs/02-接口契约.md` | 事件 / 信控 / 健康 API 契约与错误码 |
| `docs/03-开发计划与冒烟测试.md` | 里程碑、每步任务、冒烟门禁与通过标准 |
| `docs/04-下一期交付要求.md` | Demo 后转向试点验收的交付范围、指标、冒烟与里程碑 |
| `docs/05-原一期交付要求.md` | 原一期需求基线、逐项完成状态和完成判断 |
| `docs/摄像头数据需求规范.md` | 甲方需提供的摄像头 RTSP、截图、测试视频和区域标定数据格式 |
| `F01_Public_Security/` | F01 人员聚集完整独立项目 |
| `F02_Public_Security/` | F02 翻越护栏完整独立项目 |
| `F03_Public_Security/` | F03 护学让行完整独立项目 |
| `F04_Public_Security/` | F04 路口信控完整独立项目 |

## 快速开始（开发板上）

```bash
cd /opt/Public_Security
python3 scripts/run_smoke.py     # 全部冒烟测试（无第三方依赖，numpy/pyyaml 即可）
python3 scripts/run_demo.py      # 启动演示: F01-F04 四场景闭环 + 本地值守台, HTTP :8080
python3 scripts/run_model_check.py   # 真实模型自检: YOLO + RTMPose + Qwen3VL
python3 scripts/run_demo.py --detector onnx   # 板端真实模型启动
python3 scripts/run_demo.py --config config/site.real.yaml --detector onnx \
  --frames 60 --port 18082 --data /tmp/k3real   # 真实 mp4 回放全链路
python3 scripts/rtsp_probe.py "rtsp://user:pass@IP:554/stream"   # RTSP 连通性
python3 scripts/run_demo.py --config config/site.rtsp.yaml --detector onnx \
  --loop --port 18083 --data /opt/Public_Security/data-rtsp      # RTSP 实时接入
python3 scripts/run_demo.py --config config/site.detect.yaml --detector onnx \
  --video /usr/share/yolo-demo/2.mp4 --loop --port 18082 \
  --data /opt/Public_Security/data-detect   # 真实场景样片检测回放
python3 scripts/replay_detect.py --config config/site.fence.yaml \
  --video /opt/Public_Security/data/fence-demo/netease_video.mp4 \
  --output /opt/Public_Security/output/fence-result --detector onnx   # 导出翻越检测结果
python3 scripts/render_detection_video.py original.mp4 report.json annotated_25fps.mp4   # 低帧率检测结果平滑叠加
python3 scripts/seg_probe.py --video /opt/Public_Security/data/fence-demo/netease_video.mp4 --time 3.2   # YOLO11s 实例分割试跑
python3 scripts/custom_detect_probe.py --video /opt/Public_Security/data/fence-demo/netease_video.mp4 --time 3.2   # 16 类道路模型试跑
```

启动后可访问：

- `http://192.168.1.179:8080/` 本地值守台（在线率 / 算法状态 / 未处理事件 / 磁盘 / 信控模式）
- `http://192.168.1.179:8080/api/health` 设备健康
- `http://192.168.1.179:8080/api/events` 事件列表（Header: `X-Token: demo-duty-token`）
- `http://192.168.1.179:8080/api/signal/readback` 信号机回读
- `http://192.168.1.179:18083/` RTSP 实时值守台（含实时画面）
- `http://192.168.1.179:18082/` 真实 MP4 场景检测回放（含检测框与目标计数）
- `http://192.168.1.179:18083/api/preview?camera_id=cam-rtsp-01` 最新分析帧（Header: `X-Token: demo-duty-token`，返回 JPEG）
- `http://192.168.1.179:18083/api/preview/stream?camera_id=cam-rtsp-01&token=demo-duty-token` MJPEG 低延迟实时画面
- WebUI“区域标定”使用 `GET/PUT /api/zones`；保存需 admin/config 令牌，区域覆盖写入配置旁的 `.zones.json`
- WebUI“视频接入”使用 `GET/PUT /api/sources` 和 `POST /api/sources/upload`；支持 RTSP、离线视频热切换及主动断开，覆盖写入 `.sources.json`

## 本地开发（Windows 编码机）

```bash
python tools/board.py deploy     # 同步 src/config/scripts/tests/docs 到开发板
python tools/board.py smoke      # 在板上跑冒烟
python tools/board.py exec "cd /opt/Public_Security && python3 scripts/run_demo.py"
```

## 板端开机自启（F01–F03）

板端用 systemd 模板单元托管 F01/F02/F03，开机自动拉起、异常退出自动重试，
启动时复用各项目的 `start.sh run`：

```bash
python tools/board.py deploy                     # 会把 deploy/ 一并同步到板端
python tools/board.py exec "cd /opt/Public_Security && sudo bash deploy/install_services.sh"
```

常用命令：

```bash
sudo bash deploy/install_services.sh status
sudo bash deploy/install_services.sh restart
journalctl -u public-security@F01 -f
```

细节见 `deploy/README.md`。启用 systemd 后，`start.sh bg/stop` 会拒绝执行并提示改用
`systemctl`，避免两套进程管理抢同一个端口。

## 目录结构

```
src/k3edge/        边缘软件包（domain/config/ingestion/perception/rules/events/
                   signal_link/notify/api/platform + app 编排）
config/            点位与规则配置（YAML，含四场景模板）
scripts/           run_demo.py / run_smoke.py / board_setup.sh
tests/smoke/       每模块一个冒烟测试 + 端到端闭环测试
docs/              开发文档
data/              运行期生成：事件库 SQLite、证据、审计、外发队列
tools/             本地运维工具（board.py，不上板）
```

## 技术基线

- Python 3.11+（板上 3.14），基础依赖 `numpy`、`pyyaml`；视频解码走 `ffmpeg` 子进程，板端预览优先使用 `cv2.imencode`
- API 层用标准库 HTTP（REST + SSE），SQLite 持久化，可无公网运行
- 检测器为适配接口：Demo 用合成场景 + 亮斑检测，NPU 真实模型后续按同一接口接入
- 事件证据：PPM 快照 + ffmpeg 异步截段 MP4（前 6 秒环形缓存），均附 SHA-256
