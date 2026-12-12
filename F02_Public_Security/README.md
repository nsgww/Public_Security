# F02 翻越护栏独立项目

本项目只包含 F02 翻越护栏场景，拥有独立的 `src`、`scripts`、`config`、`tests` 和运行数据目录。

前端对接文档：`docs/F02接口说明.md`、`../docs/RTSP历史记录接口说明.md`

启动：

```bash
cd /opt/Public_Security/F02_Public_Security
bash start.sh bg
```

访问：`http://<板IP>:18102/`

停止：

```bash
bash start.sh stop
```

配置：`config/site.yaml`，只需修改本项目的 RTSP 地址、区域和参数。

模型接口：

```bash
curl -H "X-Token: demo-duty-token" \
  "http://127.0.0.1:18102/api/models?camera_id=cam-f02"
```

## 视频源与离线视频

`/api/sources` 返回当前保存并生效的配置值，不一定是视频原始参数。离线视频推荐默认
`704×576 / 10fps`；`width/height` 同时为 `0` 表示保持原分辨率，大于 `0` 表示缩放。
两者必须同时为 `0` 或同时大于 `0`，`fps` 范围为 1..30，否则保存失败并返回
`400 E_BAD_REQUEST`。RTSP 建议子码流 `Channels/102` 分析、主码流 `Channels/101` 录像。
