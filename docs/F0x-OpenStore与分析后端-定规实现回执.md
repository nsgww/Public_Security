# F0x · OpenStore 与分析后端职责与接口定规实现回执

## 1. 回执信息

| 项 | 内容 |
|---|---|
| 对照文件 | `F0x-OpenStore与分析后端-职责与接口定规(2).md` |
| 核查范围 | F01 人员聚集、F02 护栏翻越、F03 护学让行分析后端 |
| 核查版本 | Git `70fc0f0`（2026-12-10 19:40:32 +0800）及当前未提交整改工作区 |
| 最近更新 | 2026-12-11 |
| 核查方式 | 当前仓库源码、配置、接口文档、全量 `compileall`、`git diff --check` 及临时集成验证 |
| 运行态结论 | 目标板 `192.168.1.179` SSH 连接超时；本轮代码尚未同步、重启和板端复测 |

## 2. 总体结论

当前分析后端已完成本轮定规 P0/P1 源码整改；静态检查和临时集成验证通过。
由于目标板不可达，当前结论是“源码对齐完成、部署与运行验收待完成”，不能回执为板端全部验收通过。

| 定规能力 | 当前状态 | 回执结论 |
|---|---|---|
| `POST /api/reload` 换模 | 已实现 | 可进入联调 |
| `/api/health` 磁盘及多路汇总 | 已实现 | 可进入联调 |
| 配置草稿、版本、发布、回滚 | 已整改 | 发布/回滚失败可恢复磁盘与运行态，审批请求支持成功结果幂等重试 |
| 审批发布与审计 | 已整改 | 审批仅在发布及热加载成功后消费，同时记录令牌角色和请求 operator |
| 配置导入与点位复制 | 已实现 | 支持差异预览、摄像机映射和区域绑定校验；复制 zones/params 到草稿 |
| 隔离回放验规则 | 已实现 | 可进入联调 |
| 三场景模板套用 | 已实现 | 可进入联调 |
| F02 前后录像证据链 | 已整改 | 原始+脱敏双证据，默认脱敏，raw 仅管理员带理由访问 |
| F03 作息日历 | 已实现 | 可进入联调 |
| F03 放学黄闪与人工接管 | 已整改 | 已鉴权，并区分规则期望、请求状态和实际回读输出 |
| 双码流与摄像机接入 | 已实现主体 | 主码流录像、子码流推理、时间偏差状态、ONVIF 发现/探测及点位台账；待板端实测 |
| 隐私脱敏 | 已实现主体 | F01/F02/F03 支持人脸和号牌模型及 balanced 保底脱敏；待实景漏检率验证 |

## 3. 接口逐项回执

### 3.1 健康接口

状态：已实现。

`GET /api/health` 已返回：

- `disk.used_percent/free_bytes/total_bytes/path`
- `cameras.total/online/offline/reconnecting`
- `sources[]`
- `sources[].fps/preview_fps/inference_ms/frozen`
- `counts.events_open`

三项目实现位置：

- `F01_Public_Security/src/k3edge/platform/health.py`
- `F02_Public_Security/src/k3edge/platform/health.py`
- `F03_Public_Security/src/k3edge/platform/health.py`

`cameras.total` 当前由 `sources` 数量计算，与 `sources.length` 一致。配置热更新删除点位后是否会遗留旧 source，仍需运行态验证。

### 3.2 换模接口

状态：已实现。

三项目均实现 `POST /api/reload`，支持：

- `X-Token` 鉴权
- 根据 `runtimePath` 或 `current-roles.json` 解析模型
- 重建当前检测模型
- 返回模型版本与执行后端
- 写入换模审计

F02 同时处理主检测模型与 `cv-pose` 姿势模型。

主要实现：

- `F01_Public_Security/src/k3edge/api/server.py`
- `F02_Public_Security/src/k3edge/api/server.py`
- `F03_Public_Security/src/k3edge/api/server.py`
- 各项目 `src/k3edge/config/roles.py`

### 3.3 配置草稿、发布与回滚

状态：已整改，待板端运行验收。

已实现接口：

- `GET /api/config/draft`
- `PUT /api/config/draft`
- `GET /api/config/versions`
- `POST /api/config/publish`
- `POST /api/config/rollback`

已实现能力：

- 草稿校验和原子写入
- 主 YAML 与 zones、sources、thresholds、models 等旁路配置一并快照
- 版本 SHA-256
- 内容相同版本不重复生成
- 回滚后重新加载规则、视频源和信控
- 发布、回滚成功或失败写审计
- 发布/回滚事务快照和失败恢复
- 审批仅在落盘及热加载成功后消费
- 同一审批号成功重试返回持久化结果，并标记 `idempotent=true`
- 审计同时记录令牌角色与请求 `operator`

约束：

- 发布仍要求已批准的 `approval_id`，由 OpenStore 完成提交、审批、发布流程。
- `operator` 来自请求体，用于审计展示，不替代 `X-Token` 鉴权；具体账号真实性仍由 OpenStore 账号体系和反向代理可信透传保证。

### 3.4 审批

状态：已整改，待板端运行验收。

已实现：

- 配置员提交审批
- 审批绑定草稿 SHA-256
- 管理员批准或驳回
- 禁止申请人自审
- 草稿变更后旧审批不可发布
- 审批查询及状态持久化
- 发布失败后审批保持 `approved`，可修复问题后重试
- 发布成功结果持久化，支持请求幂等重试
- 审计保留角色并记录 OpenStore 透传的 `operator`

### 3.5 回放验规则

状态：已实现。

已实现接口：

- `POST /api/replay/run`
- `GET /api/replay/{job_id}`

已实现行为：

- 支持文件片段、摄像机、场景和 `config_ref`
- 支持当前配置、草稿和历史版本
- 使用独立临时数据目录
- 回放期间关闭真实信控、通知和证据写入
- 不写入在线事件库
- 返回 `timeline/model_version/config_version/isolated`
- 时间线包含触发时间、规则阶段、严重级别和命中标记

### 3.6 场景模板

状态：已实现。

三项目均提供 F01、F02、F03 模板，并实现：

- `GET /api/templates`
- `GET /api/templates/{template_id}`
- `POST /api/templates/{template_id}/apply`

模板应用后：

- 写入配置草稿
- 不自动发布
- 返回 `requires_zone_calibration=true`
- 返回 `published=false`

F03 点位复制时会保留目标点位日历。

### 3.7 配置导入、绑定校验与同类点位复制

状态：已实现，待板端运行验收。

三项目均实现：

- `POST /api/config/import/preview`：校验导入配置并返回摄像机、场景和区域语义差异。
- `POST /api/config/import/apply`：按 `preview_id` 将已预览且哈希一致的配置写入草稿。
- `POST /api/config/copy`：在同场景点位间复制 `zones/params`，不自动发布。

导入预览会执行：

- 导入体积、结构和完整配置加载校验。
- 导入摄像机到现有摄像机的完整映射校验，禁止重复目标。
- 场景到摄像机的绑定校验。
- 区域 ID 唯一性及 F01/F02/F03 必需区域语义校验。
- F03 车道、停止线和冲突区的 `lane_id` 一致性校验。
- RTSP 凭据脱敏，保留目标点位已有 `credential_ref`。
- 预览结果限量、限时持久化，并以 SHA-256 绑定实际应用内容。

复制结果仅进入草稿并返回 `requires_zone_calibration=true`；F03 不覆盖目标点位日历。

主要实现：

- 三项目 `src/k3edge/config/imports.py`
- 三项目 `src/k3edge/config/templates.py`
- 三项目 `src/k3edge/api/server.py`

### 3.8 视频接入、双码流与点位台账

状态：源码主体已实现，待真实摄像机和长稳运行验收。

三项目当前支持：

- RTSP 凭据拆分保存和返回脱敏。
- `inference_stream` 子码流推理与 `record_stream` 主码流录像。
- 主、子码流时间偏差校准状态；超限时暂停主码流证据关联并回退。
- 输入实测码率、冻结、过曝、欠曝、模糊和遮挡等健康状态。
- `GET /api/onvif/discover` 发现设备。
- `POST /api/onvif/probe` 使用凭据查询设备信息、Profiles 和流地址。
- `GET/PUT /api/cameras` 维护安装高度、视角、遮挡、权限和夜间可用性等点位台账。

说明：

- ONVIF 发现返回本轮 WS-Discovery 收到并去重后的设备，不保证发现跨网段、被防火墙阻断或关闭发现功能的设备。
- GB/T 28181-2022 网关接入按当前项目决定暂不实现，不计入本轮整改完成项。
- 双码流时间偏差、异常回退、实测码率和画质诊断仍需在目标摄像机上连续验证。

### 3.9 隐私脱敏

状态：源码已实现，待实景准确率和性能验收。

F01/F02/F03 均支持：

- 从 `/var/lib/models/face` 和 `/var/lib/models/plate` 对应 OpenStore role 加载人脸、号牌模型。
- 专用后台线程异步检测，不修改推理原帧。
- 预览、快照和脱敏证据副本使用检测框像素化。
- 模型暂不可用或漏检时，使用人员顶部和车辆下部的局部 `balanced` 保底区域，避免整个人体模糊。
- `/api/health` 的 `sources[].privacy_detection` 返回模型加载、执行后端、数据年龄、错误和检测数量。

F02 额外保存 raw/privacy 双证据；F01/F03 沿用单证据输出，但对外证据查看和导出要求填写理由并记审计。

## 4. F02 前后录像证据链回执

状态：已整改，待板端运行验收。

### 4.1 已实现

- 默认前录 10 秒、后录 20 秒
- 内存环形帧缓存
- 后录窗口等待
- 录像缺失、失败和截断信息持久化
- 快照与录像 SHA-256
- 事件与证据 ZIP 导出
- 断流时保留事件和已生成证据
- 证据隐私处理 fail-closed
- 同时生成脱敏推理帧证据和主码流原始证据
- 默认播放、导出脱敏版本
- 原始版本仅管理员填写 `reason` 后访问
- manifest JSON 与兼容二进制播放接口
- 证据状态统一为 `pending/ready/truncated/missing`
- 记录 SHA-256、前后偏移、实际起止时间和来源

主要配置：

```yaml
evidence:
  pre_s: 10
  post_s: 20
```

主要实现：

- `F02_Public_Security/src/k3edge/events/clips.py`
- `F02_Public_Security/src/k3edge/events/main_stream.py`
- `F02_Public_Security/src/k3edge/events/manager.py`
- `F02_Public_Security/src/k3edge/api/server.py`

### 4.2 当前契约

- `GET /api/events/{id}/evidence`：返回 `event_id/clips/quality/event_quality`。
- `clips[]` 包含 `evidence_id/variant/status/sha256/start_offset_s/end_offset_s/url`。
- 指定 `evidence_id` 或兼容参数 `stage` 时返回文件二进制，`reason` 必填。
- `variant` 默认 `privacy`；`raw` 仅管理员。
- `GET /api/events/{id}/export` 同样要求 `reason`，并按 `variant` 导出。

产品口径已确定为原始证据和脱敏副本同时保存、默认对外脱敏、授权管理员按理由访问原始证据。

## 5. F03 作息日历与黄闪回执

状态：已整改，真实灯控设备联调待验。

### 5.1 已实现

- `GET /api/f03/calendar`
- `PUT /api/f03/calendar`
- 工作日、节假日和临时调整校验与持久化
- 日历发布后实时更新规则
- `/api/f03/status` 返回：
  - `calendar.active`
  - `calendar.warning`
  - `warning_active`
  - `warning_requested`
  - `warning_output_active`
  - `warning_output_state`
  - `manual_takeover`
- 警示时段自动产生或撤销黄闪需求
- 人工接管时关闭自动需求
- 当前默认信控模式为 `sim`，不会直接驱动真实灯控
- `/api/f03/status` 要求任一有效令牌
- `/api/f03/manual-crossing` 和 `/api/f03/takeover` 要求 config/admin

### 5.2 状态语义

- `warning_active` 保持为规则期望黄闪的兼容字段。
- `warning_requested` 表示已向信控提出的请求。
- `warning_output_active/warning_output_state` 与 `signal` 表示设备回读的实际输出。
- 真实灯控仍需在目标设备启用授权并完成失败场景联调。

## 6. 对定规第 10 章缺陷的逐条答复

### 6.1 预览会话不回收

代码状态：已修复，待板端复测。

当前实现包括：

- 客户端断开检测
- 预览 stall 超时退出
- `finally` 释放 overlay 消费者和 preview limiter
- `tools/preview_reclaim_test.py` 专项验证脚本

验收要求：客户端全部断开后，`runtime_guard.preview_streams.active` 应在超时时间内恢复为 0。

### 6.2 `overlay=0` 被烧入检测框

代码状态：已修复，待板端复测。

当前普通预览和 overlay 预览使用两个独立的 `PreviewStore`：

- `overlay=0` 读取普通 preview
- `overlay=1` 读取 overlay preview

overlay 消费者独立计数，不再用单一全局帧覆盖两类消费者。

### 6.3 两板渲染行为不一致

源码状态：已统一，部署状态待确认。

F01/F02/F03 当前使用相同的 `src/k3edge/perception/overlay.py`，标签、检测框和横幅绘制逻辑一致。仍需确认 192.168.1.179 与 192.168.1.200 部署的是同一 Git 版本。

### 6.4 证据快照非原子

代码状态：已修复。

当前快照写入流程：

1. 写临时文件
2. `flush + fsync`
3. `os.replace` 原子改名
4. 启动时清理残留 `.tmp`
5. 启动核验路径、文件存在性和 SHA-256

### 6.5 file 源播完清源

代码状态：原行为已改变。

离线文件播完后现在进入 `exhausted` 状态，不再把配置源自动改为 `none`。默认仍不循环播放，播完后不会产生新预览帧；OpenStore 可继续保留“重新播放”入口。

### 6.6 F02 params 与录像时长端点

当前实际口径如下：

| 配置项 | 读取 | 写入 | 生效方式 |
|---|---|---|---|
| F02 `scenarios[].params` | `GET /api/zones` 返回 `scenarios[].params` | 通过 `PUT /api/config/draft` 修改完整场景配置 | 审批、发布后热加载 |
| F02 zones | `GET /api/zones` | `PUT /api/zones` | 直接保存旁路配置 |
| `evidence.pre_s/post_s/segment_s/enabled` | `GET /api/config/draft` | `PUT /api/config/draft` | 审批、发布后立即重建并切换证据管线 |

说明：

- 当前没有独立 params API。
- `PUT /api/zones` 只写 zones，不写 params。
- 当前没有独立 evidence settings API。
- 发布或回滚后的 `reload_config()` 会先构建新 `ClipBuffer/ClipRecorder` 和主码流路由，
  成功后原子切换并关闭旧管线；构建失败时保留旧运行态。

## 7. 三项目一致性

公共底座基本同源，包括：

- 健康接口
- 换模
- 配置生命周期
- 审批
- 配置导入差异预览与绑定校验
- 同类点位配置复制
- 回放
- 模板
- ONVIF 发现/探测和摄像机点位台账
- 主码流录像、子码流推理及时间偏差状态
- 人脸/号牌脱敏
- 预览会话回收
- overlay 分流
- 快照原子写入

当前有意保留的差异：

- F02 同时生成 raw/privacy 双证据，F01/F03 沿用单证据链。
- F03 模板复制额外保护目标日历。
- F03 具备学校日历、人工过街、接管和信控回读字段。

## 8. 联调检查单回执

- [x] `GET /f0*-api/health` 含磁盘与摄像机汇总字段（源码已实现）
- [x] `POST /f0*-api/reload` 可执行换模（源码已实现）
- [x] draft、publish、rollback、versions 具备失败恢复和成功重试幂等
- [x] 审批仅在发布成功后消费，审计同时记录角色和 operator
- [x] 配置导入支持差异预览、摄像机映射和区域绑定校验
- [x] 同类点位可复制 zones/params 到草稿，并要求重新标定
- [x] replay 独立仿真通道已实现，不写在线告警和信控
- [x] 三场景模板可套用，写入草稿并提示重新校准
- [x] F02 evidence/export 提供 raw/privacy 双证据、标准状态与兼容播放契约
- [x] F03 calendar 可读写
- [x] F03 status/控制接口已鉴权，并区分黄闪期望、请求和实际回读
- [x] ONVIF、摄像机点位台账和主录子推双码流源码已实现
- [x] 三项目人脸/号牌脱敏及健康状态已实现
- [~] 目标板部署、真实灯控、双码流长稳和断流/磁盘不足证据场景待运行验收

## 9. 剩余联调验证

本次计划内源码 P0/P1 缺口已整改。

### 9.1 已完成的本地验证

- F01/F02/F03 全量 `python -m compileall` 通过。
- `git diff --check` 通过。
- 已修改源码的 IDE 代码诊断无新增错误。
- 临时集成脚本已验证配置发布失败恢复、审批成功重试幂等。
- 临时集成脚本已验证 F02 raw/privacy 双回调、分段缺口 `truncated`、manifest 和权限。
- 临时集成脚本已验证证据管线热切换、旧录像器关闭及失败保留旧运行态。

### 9.2 板端待验证

仍需在目标板完成：

1. 在目标板执行 preview reclaim 专项测试。
2. 验证 `overlay=0/1` 同时访问时画面完全隔离。
3. 核对两块板部署版本与渲染结果。
4. 验证 F02 断流、磁盘不足、前窗不足和后窗不足时的证据状态。
5. 强制制造配置落盘、热加载失败，验证主配置、sidecar、草稿、版本和审批均恢复。
6. 使用真实主/子码流验证时间偏差校准、超限暂停关联和恢复行为。
7. 验证 ONVIF 跨网段、防火墙、错误凭据和多 Profile 返回。
8. 以日夜、逆光、遮挡样本验证人脸/号牌脱敏漏检率及性能影响。
9. 验证 F03 令牌 401/403/200、黄闪请求与真实回读不一致时的页面展示。

## 10. 最终回执

分析后端当前可回执为：

> F01/F02/F03 本轮计划内源码整改已完成：配置发布/回滚具备失败恢复与审批幂等，配置导入具备差异预览和绑定校验，同类点位支持复制；主码流录像、子码流推理、ONVIF 和点位台账主体已实现；三项目已接入人脸/号牌脱敏；F02 已实现原始和脱敏双证据及标准契约，证据时长发布后可热生效；F03 控制接口已鉴权并区分黄闪期望和实际输出。2026-12-11 全量源码编译与 `git diff --check` 通过，临时集成验证通过。因目标板 `192.168.1.179` SSH 不可达，本轮代码尚未同步和重启，真实灯控、真实摄像机及异常场景运行验收仍需按第 8、9 节补做。GB/T 28181-2022 网关按当前决定暂不实现。

