# F04 路口信控独立项目

本项目只包含 F04 农村路口临时信号控制场景，拥有独立的 `src`、`scripts`、`config`、`tests` 和运行数据目录。

前端对接文档：`docs/F04前端接口说明.md`

启动：

```bash
cd /opt/Public_Security/F04_Public_Security
bash start.sh bg
```

访问：`http://<板IP>:18104/`

停止：

```bash
bash start.sh stop
```

配置：`config/site.yaml`，只需修改本项目的 RTSP 地址、区域和参数。

模型接口：

```bash
curl -H "X-Token: demo-duty-token" \
  "http://127.0.0.1:18104/api/models?camera_id=cam-f04"
```
