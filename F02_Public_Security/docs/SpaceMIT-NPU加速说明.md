# SpaceMIT NPU 加速说明

版本：`1.0`  
适用设备：SpacemiT K3 Pico-ITX  
适用项目：公安视频智能分析系统 F01-F04  
更新日期：2026-12-02

## 1. 结论

本项目使用 SpaceMIT 提供的 ONNX Runtime Execution Provider 实现检测模型
NPU 加速，不直接调用 NPU 驱动，也不自行实现神经网络算子。

当前加速链路：

```text
RTSP/视频文件
  -> ffmpeg CPU 解码
  -> CPU 图像缩放、填充和归一化
  -> ONNX Runtime
      -> SpaceMITExecutionProvider：执行 NPU 支持的算子
      -> CPUExecutionProvider：执行 NPU 不支持的算子
  -> CPU 检测框解码和 NMS
  -> CPU 目标跟踪、业务规则和事件处理
```

因此准确表述是：

> 检测模型使用 SpaceMIT NPU 加速，并非整条视频分析链路全部运行在 NPU。

## 2. 实现方式

### 2.1 注册执行提供器

模型加载前导入厂商运行时模块：

```python
import spacemit_ort
```

导入 `spacemit_ort` 后，ONNX Runtime 才能识别：

```text
SpaceMITExecutionProvider
```

### 2.2 设置 Provider 顺序

创建 ONNX Runtime 会话时按以下顺序指定：

```python
import onnxruntime as ort

providers = [
    "SpaceMITExecutionProvider",
    "CPUExecutionProvider",
]

session = ort.InferenceSession(
    model_path,
    sess_options=options,
    providers=providers,
)
```

执行原则：

1. SpaceMIT EP 支持且可执行的算子分配给 NPU。
2. 不支持的算子回退到 CPU。
3. 如果 SpaceMIT EP 加载失败，整个会话回退为纯 CPU。

### 2.3 CPU 回退

代码会捕获以下异常并回退 CPU：

- `spacemit_ort` 不存在。
- SpaceMIT EP 注册失败。
- 模型与 EP 不兼容。
- EP 会话创建失败。
- EP 创建后未被 ONNX Runtime 激活。

回退会话使用：

```python
providers=["CPUExecutionProvider"]
```

核心实现位于：

`src/k3edge/perception/onnx_yolo.py`

### 2.4 当前模型输入

典型检测模型输入：

```text
名称：images
形状：[1, 3, 640, 640]
类型：float32
范围：0.0-1.0
颜色：RGB
布局：NCHW
```

检测后处理仍由 CPU 完成：

- 输出张量解码
- xywh 转 xyxy
- 类别筛选
- 置信度过滤
- NMS
- letterbox 坐标还原

## 3. NPU 与 CPU 分工

| 处理环节 | 执行位置 | 说明 |
| --- | --- | --- |
| RTSP 拉流 | CPU | ffmpeg 子进程 |
| H.264/H.265 解码 | CPU | 当前未启用硬件解码 |
| 图像缩放、padding | CPU | letterbox |
| float32 转换和归一化 | CPU | 1×3×640×640 |
| YOLO 模型主体 | SpaceMIT NPU + CPU | 按算子支持情况分配 |
| 不支持的 ONNX 算子 | CPU | ONNX Runtime 自动回退 |
| 检测框解码、NMS | CPU | NumPy |
| 多目标跟踪 | CPU | CentroidTracker |
| F01-F04 业务规则 | CPU | 场景规则引擎 |
| 事件与证据处理 | CPU | SQLite、ffmpeg、文件系统 |
| MJPEG 预览编码 | CPU | OpenCV/Pillow |
| RTMPose | CPU | 当前固定使用 CPU EP |
| Qwen3VL VLM | CPU | llama.cpp 独立异步进程 |

RTMPose 当前实现：

```python
providers=["CPUExecutionProvider"]
```

VLM 不经过 ONNX Runtime，由 `llama-mtmd-cli` 独立运行。

## 4. 当前开发板实测

开发板：`192.168.1.179`

当前已确认：

| 场景 | 模型 | 实际 Provider |
| --- | --- | --- |
| F01 | `human_best.q.onnx` | `SpaceMITExecutionProvider` |
| F03 | `yolov8n.q.onnx` | `SpaceMITExecutionProvider` |

F01 当前观测：

| 指标 | 实测值 |
| --- | --- |
| 检测 Provider | `SpaceMITExecutionProvider` |
| 单帧检测推理 | 约 116 ms |
| 分析帧率 | 约 4.5 FPS |
| 原始预览帧率 | 约 7.5 FPS |

历史纯 CPU 检测记录约为 `554-848 ms/帧`。当前 116 ms 的数据属于运行观测，
不能替代正式对照压测；正式验收应使用相同模型、相同输入、相同线程数分别测量
CPU 和 SpaceMIT EP。

## 5. 如何判断是否启用 NPU

### 5.1 查看模型接口

```bash
curl http://127.0.0.1:18101/api/models?camera_id=cam-f01
```

重点字段：

```json
{
  "current": {
    "model_version": "human_best.q.onnx",
    "execution_provider": "SpaceMITExecutionProvider"
  }
}
```

`execution_provider=SpaceMITExecutionProvider` 表示会话已包含 SpaceMIT EP。

### 5.2 查看可用 Provider

在开发板执行：

```bash
python3 - <<'PY'
import onnxruntime as ort
import spacemit_ort
print(ort.get_available_providers())
PY
```

预期包含：

```text
SpaceMITExecutionProvider
CPUExecutionProvider
```

### 5.3 硬件探针

```bash
cd /opt/Public_Security
python3 scripts/hardware_probe.py \
  --model /var/lib/models/yolov8n.q.onnx \
  --threads 1 \
  --json output/hardware-probe.json
```

报告包含：

- 系统信息
- NPU 设备节点
- Provider 注册前后列表
- 模型输入输出
- 实际激活 Provider
- 单次推理耗时
- 理论最高 FPS

## 6. 精度一致性验证

SpaceMIT EP 必须与 CPU 输出进行一致性比对，不能只检查 Provider 名称。

执行：

```bash
cd /opt/Public_Security
python3 scripts/ep_consistency.py \
  --model /var/lib/models/yolov8n.q.onnx \
  --video /path/to/test.mp4 \
  --seconds 0 2 4 \
  --threads 1 \
  --output output/ep-consistency.json
```

默认判定条件：

| 项目 | 默认标准 |
| --- | --- |
| 类别 | 必须一致 |
| 检测框 IoU | 不低于 `0.35` |
| 置信度差 | 不超过 `0.05` |
| 框坐标最大偏差 | 不超过 `3 px` |
| 额外检测 | 不允许 |
| NPU 漏检 | 不允许 |

脚本会分别创建 CPU 和 SpaceMIT 会话，对同一帧执行原始张量推理，并统计：

- CPU 检测数
- NPU 检测数
- 匹配数
- NPU 漏检数
- NPU 额外检测数
- CPU/NPU 推理耗时
- 原始输出最大绝对误差

脚本位置：

```text
scripts/ep_consistency.py
```

## 7. Provider 激活与完整 NPU 覆盖的区别

`session.get_providers()` 返回：

```text
SpaceMITExecutionProvider
CPUExecutionProvider
```

只能说明该会话注册了 SpaceMIT EP，不能证明：

- 100% 算子运行在 NPU。
- 每一层都没有 CPU 回退。
- 多路并发时 NPU 利用率达到目标。
- 模型在整个验收样本集上的精度满足要求。

严格验收还需要补充：

1. SpaceMIT 工具链的算子覆盖报告。
2. ONNX Runtime 逐节点 profiling。
3. CPU 与 NPU 的对照时延。
4. 精度一致性报告。
5. 两路并行、连续 72 小时压力测试。

## 8. 当前限制

- 不同 ONNX 模型对 SpaceMIT EP 的兼容性不同。
- 部分模型可能初始化失败、运行报错或发生算子回退。
- `.q.onnx` 模型需要符合厂商量化格式和算子约束。
- 当前没有自动输出逐节点 NPU/CPU 分配比例。
- 当前编码解码仍为 CPU，检测加速不能消除解码和规则处理开销。
- RTMPose 和 VLM 当前未使用 SpaceMIT EP。
- “单路约 4.5 FPS”不等于“两路各 4.5 FPS”；多路容量必须单独压测。

## 9. 常见问题

### 9.1 显示 CPUExecutionProvider

检查：

```bash
python3 -c "import spacemit_ort; import onnxruntime as ort; print(ort.get_available_providers())"
```

如果列表没有 `SpaceMITExecutionProvider`：

- 检查 `spacemit_ort` 是否安装。
- 检查当前 Python 环境是否正确。
- 检查厂商运行时库和依赖版本。
- 检查模型是否触发 EP 初始化异常。

### 9.2 EP 已加载但速度没有提升

可能原因：

- 模型大量算子回退 CPU。
- 输入尺寸过大。
- CPU 前后处理占主导。
- 多路并发导致资源竞争。
- 模型量化格式不适合当前 EP。

### 9.3 换模型后无法启动

处理顺序：

1. 使用 `onnx_probe.py` 检查输入输出。
2. 使用 `hardware_probe.py` 检查 Provider 和单次推理。
3. 使用 `ep_consistency.py` 检查精度。
4. 不兼容时回退原模型或使用 SpaceMIT 工具链重新编译量化模型。

## 10. 相关文件

| 文件 | 用途 |
| --- | --- |
| `src/k3edge/perception/onnx_yolo.py` | SpaceMIT EP 注册、会话创建和 CPU 回退 |
| `src/k3edge/ingestion/rtsp.py` | ffmpeg RTSP 解码与低延迟拉流 |
| `src/k3edge/perception/rtmpose.py` | RTMPose CPU 推理 |
| `scripts/hardware_probe.py` | 硬件、Provider、模型和耗时探测 |
| `scripts/ep_consistency.py` | CPU 与 SpaceMIT EP 精度一致性验证 |
| `scripts/run_model_check.py` | 检测、姿态和 VLM 整体自检 |
| `tests/smoke/test_31_model_switch.py` | 模型切换与 Provider 激活检查 |
| `docs/03-开发计划与冒烟测试.md` | 板端实测记录 |

## 11. 最终说明

本项目已经完成 SpaceMIT ONNX Runtime EP 接入，检测模型可以选择
`SpaceMITExecutionProvider`，不可用时自动回退 CPU。

当前 F01 和 F03 检测模型已观测到 SpaceMIT EP 激活。正式一期验收仍需提交
逐节点覆盖、CPU/NPU 对照性能、精度一致性和多路长时间稳定性证据，不能仅凭
Provider 名称认定全部模型和全部算子均已获得 NPU 加速。
