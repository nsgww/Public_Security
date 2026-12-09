# F02 ONVIF 与摄像机点位接口返回说明

接口成功时统一返回：

```json
{
  "ok": true,
  "data": {}
}
```

## 1. GET `/api/onvif/discover`

返回发现到的 ONVIF 摄像机列表。

```json
{
  "ok": true,
  "data": {
    "items": [
      {
        "endpoint": "urn:uuid:camera-01",
        "xaddrs": [
          "http://192.168.1.20/onvif/device_service"
        ],
        "types": [
          "dn:NetworkVideoTransmitter"
        ],
        "scopes": [
          "onvif://www.onvif.org/name/FenceEast"
        ],
        "address": "192.168.1.20"
      }
    ]
  }
}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `data.items` | array | 发现到的摄像机列表；未发现设备时为空数组 |
| `endpoint` | string | ONVIF 设备唯一地址，通常是 UUID |
| `xaddrs` | string[] | 设备提供的 ONVIF 服务地址列表 |
| `types` | string[] | 设备声明的 ONVIF 类型 |
| `scopes` | string[] | 设备名称、位置、硬件等 Scope 信息 |
| `address` | string | 返回发现响应的设备 IPv4 地址 |

## 2. POST `/api/onvif/probe`

返回 ONVIF 设备信息、媒体 Profile 和每个 Profile 对应的 RTSP 地址。

```json
{
  "ok": true,
  "data": {
    "device": {
      "Manufacturer": "Vendor",
      "Model": "IPC",
      "FirmwareVersion": "1.0",
      "SerialNumber": "SN001",
      "HardwareId": "HW001"
    },
    "profiles": [
      {
        "token": "main",
        "Name": "MainStream",
        "uri": "rtsp://192.168.1.20/Streaming/Channels/101"
      },
      {
        "token": "sub",
        "Name": "SubStream",
        "uri": "rtsp://192.168.1.20/Streaming/Channels/102"
      }
    ]
  }
}
```

### `data.device`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `Manufacturer` | string | 摄像机厂商 |
| `Model` | string | 摄像机型号 |
| `FirmwareVersion` | string | 固件版本 |
| `SerialNumber` | string | 设备序列号 |
| `HardwareId` | string | 硬件标识 |

### `data.profiles`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `profiles` | array | 摄像机媒体 Profile 列表 |
| `token` | string | Profile 唯一标识，后续查询流地址时使用 |
| `Name` | string | Profile 名称，通常用于区分主码流和子码流 |
| `uri` | string | 该 Profile 对应的 RTSP 拉流地址 |