# RTSP 历史记录接口说明（F01 / F02 / F03）

## 1. 接口用途

`GET /api/rtsp-history` 用于返回分析服务最近保存的 RTSP 视频地址，供前端在“视频接入”弹窗中提供历史地址下拉选择或快速填充。

地址来自以下两个入口：

- **手动输入（`source=manual`）**：通过 `PUT /api/sources` 保存 RTSP 视频源时自动记录；若主码流录像地址与子码流推理地址不同，两个地址都会记录。
- **ONVIF 探测（`source=onvif`）**：通过 `POST /api/onvif/probe` 成功读取摄像机 Profiles 后，自动记录每个 Profile 返回的 RTSP 地址，并附带 Profile 名称和设备端点。

服务启动时，如果当前生效配置中已有 RTSP 地址且尚未在历史记录中，也会自动补录一条。

## 2. 各场景访问地址

| 场景 | 默认点位 `camera_id` | 板端直连地址 |  |
| --- | --- | --- | --- |
| F01 人员聚集 | `cam-f01` | `http://192.168.1.179:18101/api/rtsp-history?camera_id=cam-f01` |  |
| F02 护栏翻越 | `cam-f02` | `http://192.168.1.179:18102/api/rtsp-history?camera_id=cam-f02 |      |
| F03 护学让行 | `cam-f03` | `http://192.168.1.179:18103/api/rtsp-history?camera_id=cam-f03` |  |

## 3. 请求说明

```http
GET /api/rtsp-history?camera_id=cam-f01
X-Token: demo-admin-token
```

### 3.1 请求头

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `X-Token` | 是（板端直连） | 角色令牌，要求 `admin` 或 `config` 权限；也支持查询参数 `?token=<令牌>` |

### 3.2 查询参数

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `camera_id` | string | 否 | 点位标识。省略时默认取当前服务的第一个点位；若传入不属于当前服务的点位（例如在 18101 上查 `cam-f02`），返回 `404 E_NOT_FOUND` |

> 注意：历史记录按**服务实例**保存，查询结果返回该服务最近使用的全部 RTSP 地址（最多 10 条），不会按 `camera_id` 过滤；每条记录会通过 `camera_id` 字段标明当时保存它的点位。

## 4. 记录与去重规则

1. **容量上限**：每个服务最多保留 **10 条**（返回字段 `limit=10`），超出后最早未使用的记录被移除。
2. **去重置顶**：以脱敏后的 `uri` 作为唯一键。重复保存或再次探测到相同地址时，不新增条目，而是将该条移至列表首位，刷新 `last_used_at`，并将 `use_count` 加 1。
3. **排序**：按 `last_used_at` 倒序排列（时间精确到秒，同一秒内保持写入顺序）。
4. **凭据安全**：写入前自动剥离 `rtsp://user:password@host/...` 中的用户名和密码。历史文件和接口返回值中均不包含明文密码。
5. **与配置版本的关系**：历史记录属于运行时辅助数据，不参与配置发布、回滚或导入导出。

## 5. 返回字段说明

### 5.1 `data` 顶层字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `camera_id` | string | 本次查询对应的点位标识 |
| `limit` | int | 历史记录最大保留条数，固定为 `10` |
| `items` | array | 历史记录列表，无记录时返回空数组 `[]` |

### 5.2 `items[]` 元素字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `uri` | string | 已剔除账号密码的 RTSP 地址，如 `rtsp://192.168.1.82:554/Streaming/Channels/101` |
| `source` | string | 来源：`manual`（手动输入保存）或 `onvif`（ONVIF 探测获取） |
| `camera_id` | string | 保存该地址时的点位标识；ONVIF 探测阶段未绑定具体点位时可能为空字符串 |
| `label` | string | 地址标签。ONVIF 记录为 Profile 名称或 token（如 `主码流`、`profile1`）；手动记录通常为空字符串 |
| `endpoint` | string | ONVIF 设备服务端点（如 `http://192.168.1.82/onvif/device_service`）；手动记录为空字符串 |
| `last_used_at` | string | 最近保存/使用时间，ISO 8601 格式（带板端时区偏移，如 `2026-12-11T19:15:02+08:00`） |
| `use_count` | int | 该地址累计被记录的次数（首次为 `1`，重复保存/探测递增） |

## 6. 响应示例

### 6.1 F01（含手动与 ONVIF 混合记录）

```json
{
  "ok": true,
  "data": {
    "camera_id": "cam-f01",
    "limit": 10,
    "items": [
      {
        "uri": "rtsp://192.168.1.160:554/profile1",
        "source": "onvif",
        "camera_id": "",
        "label": "profile1",
        "endpoint": "http://192.168.1.160/onvif/device_service",
        "last_used_at": "2026-12-11T19:20:31+08:00",
        "use_count": 2
      },
      {
        "uri": "rtsp://192.168.1.82:554/Streaming/Channels/101",
        "source": "manual",
        "camera_id": "cam-f01",
        "label": "",
        "endpoint": "",
        "last_used_at": "2026-12-11T19:15:02+08:00",
        "use_count": 1
      }
    ]
  }
}
```

### 6.2 F02（暂无历史记录）

```json
{
  "ok": true,
  "data": {
    "camera_id": "cam-f02",
    "limit": 10,
    "items": []
  }
}
```

### 6.3 F03（手动保存记录）

```json
{
  "ok": true,
  "data": {
    "camera_id": "cam-f03",
    "limit": 10,
    "items": [
      {
        "uri": "rtsp://192.168.1.82:554/Streaming/Channels/102",
        "source": "manual",
        "camera_id": "cam-f03",
        "label": "",
        "endpoint": "",
        "last_used_at": "2026-12-11T19:15:02+08:00",
        "use_count": 1
      }
    ]
  }
}
```

## 7. 错误码

| HTTP 状态码 | `error.code` | 触发条件 | 处理建议 |
| --- | --- | --- | --- |
| `401` | `E_UNAUTHORIZED` | 未携带令牌、令牌无效，或使用了 `duty` 等无配置权限的令牌 | 使用 `admin` 或 `config` 令牌，或通过 代理访问 |
| `404` | `E_NOT_FOUND` | `camera_id` 不属于当前服务（如请求 18101 时传 `cam-f02`） | 按第 2 节对照表传入对应点位的 `camera_id` |
| `404` | `E_SOURCES_NOT_READY` | 服务未挂载视频源模块（`rtsp_history_not_ready`） | 检查服务是否完整启动 |

## 8. 存储与运维说明

历史记录分别保存在各项目配置目录下，采用临时文件 + `fsync` + 原子替换写入：

```text
/opt/Public_Security/F01_Public_Security/config/site.rtsp_history.json
/opt/Public_Security/F02_Public_Security/config/site.rtsp_history.json
/opt/Public_Security/F03_Public_Security/config/site.rtsp_history.json
```

若文件不存在或内容损坏，接口会安全降级为返回空列表 `[]`，不会影响视频接入和检测主流程。

## 9. 前端接入建议

1. 打开“视频接入”设置弹窗时调用 `GET /api/rtsp-history?camera_id=<当前点位>`。
2. 将 `items` 渲染为 RTSP 地址下拉候选，选中后将 `uri` 填入地址输入框；若 `endpoint` 非空，可同步回填 ONVIF 设备端点。
3. 若目标摄像机需要鉴权，由用户在密码框中补填密码（历史接口不返回密码），再调用 `PUT /api/sources` 完成连接。
