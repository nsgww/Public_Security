# 板端 systemd 开机自启

为 F01 / F02 / F03 提供 systemd 模板单元，开机自动拉起并在异常退出后重试。
服务进程以 `bianbu` 用户运行。

## 一键安装（推荐）

代码同步到板端后执行：

```bash
cd /opt/Public_Security
sudo bash deploy/one_click_deploy.sh
```

脚本会创建共享虚拟环境 `/opt/envs/Public_Security`，并启用
`--system-site-packages` 继承板端厂商提供的 `onnxruntime` 和
`spacemit_ort`。随后安装 `deploy/requirements-runtime.txt`、校验
`ffmpeg/ffprobe`、ONNX Runtime 和执行提供器，最后注册并启动服务。
若系统缺少 `ensurepip/venv`，脚本会通过 apt 自动安装当前 Python
版本对应的 `pythonX.Y-venv`，并清理失败遗留的半成品环境。

脚本同时固化以下板端环境要求（与 179 基准板一致）：

- DNS 自检：解析失败时设置临时 DNS（223.5.5.5 / 1.1.1.1，重启失效）。
- ffmpeg 与 mpp 版本配对：`ffmpeg=7:8.0.1-3ubuntu2bb1` +
  `mpp=0.1.13` 并 `apt-mark hold mpp`。mpp 1.x 的 soname 变更会导致
  ffmpeg 硬解瘫痪，必须保持该配对。
- ONNX Runtime：安装 `python3-spacemit-ort`（SpaceMIT EP），并自动卸载
  冲突的 Debian `python3-onnxruntime`（会遮蔽厂商包且双库冲突）。
- OpenCV：安装 `python3-opencv` 用于预览 JPEG 编码加速。
- RTSP 转播依赖：gst-rtsp-server、openh264enc 等，plugins 固定
  `1.28.2-1ubuntu1bb1`（bb3 依赖 mpp 1.x，不可安装）。
- 硬件解码设备权限：udev 规则与 video 组。

重建虚拟环境：

```bash
sudo bash deploy/one_click_deploy.sh --recreate
```

离线部署时可将 Python wheel 放入 `/opt/Public_Security/wheelhouse/`，
脚本会自动改用 `--no-index --find-links`，不访问公网。

只创建环境并注册自启、不立即启动：

```bash
sudo bash deploy/one_click_deploy.sh --no-start
```

同时安装并启用 RTSP 转播服务（8554 端口）：

```bash
sudo bash deploy/one_click_deploy.sh --with-rtsp-output
```

## 仅安装 systemd 服务

先把代码同步到板端（`python tools/board.py deploy`），再执行：

```bash
cd /opt/Public_Security
sudo bash deploy/install_services.sh
```

脚本会：

1. 停掉 `start.sh bg` 留下的旧进程，避免端口占用；
2. 安装 `/etc/systemd/system/public-security@.service`；
3. 对 F01/F02/F03 执行 `systemctl enable --now`；
4. 轮询 `/api/health`，逐个打印 `OK/FAIL`。

只想注册自启、不立即启动：

```bash
sudo bash deploy/install_services.sh install --no-start
```

## 常用命令

```bash
sudo bash deploy/install_services.sh status
sudo bash deploy/install_services.sh restart
sudo bash deploy/install_services.sh uninstall

systemctl status public-security@F01
journalctl -u public-security@F01 -f
```

## Runtime watchdog

The watchdog units are installed with the main service but remain disabled by
default. Enable them for the selected projects with:

```bash
sudo K3_WATCHDOG=1 bash deploy/install_services.sh install
```

The watchdog checks thread/fd counts and preview liveness every minute and
restarts a project only after two consecutive unhealthy checks. Optional
thresholds are `K3_WATCHDOG_THREADS`, `K3_WATCHDOG_FDS`,
`K3_WATCHDOG_PREVIEW_AGE_MS`, and `K3_WATCHDOG_FAILURES`.

## 端口与日志

| 实例 | 端口 | 日志 |
| --- | --- | --- |
| `public-security@F01` | 18101 | `journalctl -u public-security@F01` |
| `public-security@F02` | 18102 | `journalctl -u public-security@F02` |
| `public-security@F03` | 18103 | `journalctl -u public-security@F03` |

## F01-F03 检测画面 RTSP 输出

一个转播服务实例同时提供 F01、F02、F03 三路带检测框 RTSP，VLC 播放地址为：

```text
rtsp://192.168.1.179:8554/f01-overlay
rtsp://192.168.1.179:8554/f02-overlay
rtsp://192.168.1.179:8554/f03-overlay
```

链路：

```text
F01 MJPEG（overlay=1）
  -> GStreamer 解码 MJPEG
  -> openh264 编码 H.264
  -> GStreamer RTSP Server
  -> VLC
```

MediaMTX 官方当前没有 RISC-V 预编译包，因此使用板端已有的
GStreamer RTSP Server 提供等价服务，VLC 地址保持
`rtsp://<板卡IP>:8554/f01-overlay`。

同一挂载点的多个客户端共享一条拉流管道，最后一个客户端断开后自动释放预览连接。
`f01-rtsp-output@F01/F02/F03` 不要同时启动，否则会在 8554 端口冲突。

启动：

```bash
cd /opt/Public_Security
sudo bash deploy/install_rtsp_output.sh install
```

停止：

```bash
sudo bash deploy/install_rtsp_output.sh stop
sudo bash deploy/install_rtsp_output.sh status
```

编码器可通过环境变量覆盖：

```bash
F01_RTSP_WIDTH=1920
F01_RTSP_HEIGHT=1080
F01_RTSP_FPS=15
F01_RTSP_BITRATE=6000000
```

输出统一进 journal，按 `SyslogIdentifier=public-security-<实例>` 区分。

## 参数覆盖

复制 `deploy/service.env.example` 为 `deploy/F01.env` 等文件即可覆盖
`K3_PREVIEW_FPS`、`K3_PREVIEW_MAX_HEIGHT`、`K3_RTSP_URL` 等变量。

## 说明

- 单元是模板形式，也可单独操作某个实例：`systemctl enable --now public-security@F01`。
- 服务以 `bianbu` 运行，`start.sh` 会拒绝 root，这是刻意保留的约束。
- 修改单元后需 `systemctl daemon-reload`，`install_services.sh` 已包含。
