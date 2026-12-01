# 模型清单（M2 真实视频接入起使用）

当前 Demo（合成场景 + 亮斑检测器）**不需要下载任何模型**，板上可直接跑通。
接真实视频、上 K3 NPU 时按下表准备权重；权重文件不入库、不走 `board.py deploy` 同步。

## 1. 必需模型

| 用途 | 模型/文件 | 来源 | 大小 | 许可 |
| --- | --- | --- | --- | --- |
| 目标检测（人/车/非机动车） | `yolov8n.pt` → 导出 ONNX 640×640 INT8 | https://github.com/ultralytics/assets/releases/download/v8.2.0/yolov8n.pt | 约 6 MB（ONNX 约 12 MB） | AGPL-3.0（商用需企业授权） |
| 姿态复核（F02 翻越） | RTMPose-t 256×192（COCO 17 关键点） | 官方 ONNX SDK：https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/onnx_sdk/rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504.zip | 约 13 MB | Apache-2.0 |

跟踪算法 ByteTrack 为纯代码（Apache-2.0），**无模型权重**。

## 2. 可选模型（难例异步复核）

| 用途 | 模型/文件 | 来源 | 大小 | 许可 |
| --- | --- | --- | --- | --- |
| 端侧 VLM 复核（可选增强） | Qwen2-VL-2B-Instruct GGUF Q4_K_M | https://huggingface.co/ggml-org/Qwen2-VL-2B-Instruct-GGUF | 约 986 MB | Apache-2.0 |

原始 bf16 权重（如需自行量化）：https://huggingface.co/Qwen/Qwen2-VL-2B-Instruct （约 4.1 GB）

## 3. 下载与导出

```bash
mkdir -p models

# 目标检测
curl -L -o models/yolov8n.pt \
  https://github.com/ultralytics/assets/releases/download/v8.2.0/yolov8n.pt
pip install ultralytics
yolo export model=models/yolov8n.pt format=onnx imgsz=640 opset=12 simplify=True dynamic=False

# 可选 VLM
curl -L -o models/Qwen2-VL-2B-Instruct-Q4_K_M.gguf \
  https://huggingface.co/ggml-org/Qwen2-VL-2B-Instruct-GGUF/resolve/main/Qwen2-VL-2B-Instruct-Q4_K_M.gguf
```

RTMPose-t 的 pth/onnx 在 MMPose 模型库页面按“RTMPose-t 256x192”条目下载。
官方直链（Body7 版，解压得 `end2end.onnx` + `model_info.json`）：

```bash
wget https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/onnx_sdk/rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504.zip
unzip rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504.zip
```

如需微调的原始权重（.pth，同版本）：

```bash
wget https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504.pth
```

## 4. 上板前处理

1. ONNX 固定输入尺寸（检测 640×640，姿态 256×192，均 dynamic=False）。
2. 用进迭时空 K3 NPU 工具链（随板 SDK）完成 INT8 量化与格式转换；量化校准集用试点现场帧（日夜、雨雾、遮挡分层）。
3. 转换产物与原始权重对应关系记录版本号，事件上报的 `model_version` 与之绑定。
4. COCO 预训练类别覆盖人、小汽车、卡车、摩托车、自行车；验收前用现场样本微调为 5 类：行人、小汽车、大车、两三轮车、其他车辆。

## 5. 许可提示

YOLOv8 系列为 AGPL-3.0：作为交付产品分发时需开源相应代码或购买 Ultralytics 企业授权。
若不走企业授权，可替换为 Apache-2.0 的 YOLOX-nano，检测接口与后处理链路不变，
但技术方案与标书中的模型名称、参数量、精度指标需同步调整。

## 6. 检测档位结论（M2 前）

官方 COCO 数据（640×640）：YOLO11n 2.6M 参数 / 6.5 GFLOPs / mAP 39.5；
YOLO11s 9.4M 参数 / 21.5 GFLOPs / mAP 47.0；YOLOv8n 3.2M 参数 / 8.7 GFLOPs / mAP 37.3。

- 主检测维持 n 档：YOLOv8n 或升级 YOLO11n（同算力档，mAP 更高，2 路 1080p @8 FPS 目标可控）。
- YOLO11s 算力约为 11n 的 3.3 倍，2 路 8 FPS 需持续约 344 GOPS，K3 NPU 余量不足，
  不作为实时主检测承诺；仅用于单路、低帧率或难例复核。
- 选 YOLO11 系列同样受 AGPL-3.0 约束。

## 7. 第三方姿态转换参考（AXERA-TECH/RTMPose）

仓库：`https://huggingface.co/AXERA-TECH/RTMPose`（国内镜像 hf-mirror.com 同内容），Apache-2.0。

- 内容为 **RTMPose-M** 256×192（13.59M 参数 / 1.93 GFLOPs），不是报告口径的 RTMPose-tiny。
- 提供 `rtmpose_m_256x192.onnx` 与 `rtmpose_m_256x192_no_hs.onnx`（替换 HardSigmoid，量化友好）。
- 输入为 1×256×192×3 **NHWC、uint8、BGR**；输出 SimCC x/y（17 点 COCO），与 MMPose 官方一致。
- `.axmodel` 为 Axera NPU（AX650N 等）格式，**不能用于 SpacemiT K3**；K3 只能取 ONNX 用随板工具链重新量化转换。
- 采用建议：保持报告口径用 MMPose 官方 RTMPose-t ONNX；若改用此 RTMPose-M ONNX，
  需同步修改报告参数（3.34M→13.59M、0.36→1.93 GFLOPs），并注意 BGR/NHWC 预处理与 SimCC 解码。

## 8. 板端实际路径（2026-11-30 已上板验证）

| 用途 | 板端路径 | 实测 |
| --- | --- | --- |
| 目标检测 | `/var/lib/models/yolov8n.q.onnx`（3.4 MB，1×3×640×640 RGB） | 554 ms/帧 @8 线程 CPU EP；真实帧检出 16 目标 |
| 姿态 | `/var/lib/models/rtmpose-t/end2end.onnx`（1×3×256×192） | 32–54 ms，17 点 |
| VLM | `/var/lib/models/vlm/Qwen3VL/Qwen3VL-4B-Instruct-Q4_K_M.gguf` + `mmproj-...F16.gguf` | 640 宽单图 24 tokens 约 65 s |

运行时注意：

- `import spacemit_ort` 可注册 `SpaceMITExecutionProvider`，但量化模型在 EP 上直接段错误，
  与厂家 `/opt/YOLOVision` 文档结论一致；全部模型走 CPU EP（`intra_op_num_threads=8`）。
- 检测吞吐约 1.8 FPS（整板），双路各约 0.9 FPS；录制/跟踪可更高，检测分析帧率不能按 8 FPS 承诺。
