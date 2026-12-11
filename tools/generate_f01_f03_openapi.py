"""Generate the combined F01/F02/F03 OpenAPI 3.0 specification."""
from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "F01-F03接口说明.openapi.json"


def query(name, description, schema=None, required=False, example=""):
    return {
        "name": name,
        "in": "query",
        "description": description,
        "required": required,
        "example": example,
        "schema": schema or {"type": "string"},
    }


def header(name, description, required=False, schema=None):
    return {
        "name": name,
        "in": "header",
        "description": description,
        "required": required,
        "schema": schema or {"type": "string"},
    }


def path_param(name, description):
    return {
        "name": name,
        "in": "path",
        "description": description,
        "required": True,
        "schema": {"type": "string"},
    }


def json_body(schema, example=None, required=True, description=""):
    media = {"schema": schema}
    if example is not None:
        media["example"] = example
    result = {
        "required": required,
        "content": {"application/json": media},
    }
    if description:
        result["description"] = description
    return result


def binary_body(description, max_bytes=None, required=True):
    schema = {"type": "string", "format": "binary", "description": description}
    if max_bytes is not None:
        schema["maxLength"] = max_bytes
    return {
        "required": required,
        "content": {"application/octet-stream": {"schema": schema}},
    }


def response(description, schema=None, content_type="application/json", example=None):
    result = {"description": description, "headers": {}}
    if schema is not None:
        media = {"schema": schema}
        if example is not None:
            media["example"] = example
        result["content"] = {content_type: media}
    return result


def success(schema_ref="ApiSuccess", description="成功", example=None):
    schema = (
        {"$ref": f"#/components/schemas/{schema_ref}"}
        if isinstance(schema_ref, str)
        else schema_ref
    )
    return response(description, schema, example=example)


def standard_responses(success_response=None, *, bad=True, forbidden=True,
                       not_found=True, conflict=False, server_error=False):
    result = {"200": success_response or success()}
    if bad:
        result["400"] = {"$ref": "#/components/responses/BadRequest"}
    result["401"] = {"$ref": "#/components/responses/Unauthorized"}
    if forbidden:
        result["403"] = {"$ref": "#/components/responses/Forbidden"}
    if not_found:
        result["404"] = {"$ref": "#/components/responses/NotFound"}
    if conflict:
        result["409"] = {"$ref": "#/components/responses/Conflict"}
    if server_error:
        result["500"] = {"$ref": "#/components/responses/ServerError"}
    return result


def operation(summary, tag, *, description="", parameters=None,
              request_body=None, responses=None, public=False,
              deprecated=False):
    result = {
        "summary": summary,
        "deprecated": deprecated,
        "description": description,
        "tags": [tag],
        "parameters": parameters or [],
        "responses": responses or standard_responses(),
    }
    if request_body is not None:
        result["requestBody"] = request_body
    result["security"] = [] if public else [{"xToken": []}]
    return result


def add(paths, route, method, value):
    paths.setdefault(route, {})[method.lower()] = value


CAMERA_PARAM = query(
    "camera_id", "摄像机编号；部分单摄像机接口不传时使用默认摄像机")
OVERLAY_PARAM = query(
    "overlay", "是否返回检测框叠加画面",
    {"type": "integer", "enum": [0, 1], "default": 0})


def event_query_parameters():
    return [
        query("site_id", "站点编号"),
        query("point_id", "点位编号；与 site_id 同时传入时必须一致"),
        query("camera_id", "摄像机编号"),
        query("scenario", "场景编号", {"type": "string",
              "enum": ["F01", "F02", "F03", "DEVICE"]}),
        query("stage", "事件阶段", {"type": "string",
              "enum": ["new", "escalated", "recovered", "closed"]}),
        query("since", "开始时间，必须为带时区的 ISO 8601"),
        query("until", "结束时间，必须为带时区的 ISO 8601"),
        query("active", "仅查询未恢复/未结案事件",
              {"type": "boolean", "default": False}),
        query("disposition_status", "处置状态", {"type": "string",
              "enum": ["pending", "acknowledged"]}),
        query("page", "页码", {"type": "integer", "minimum": 1, "default": 1}),
        query("page_size", "每页条数", {
            "type": "integer", "minimum": 1, "maximum": 200, "default": 50}),
    ]


def add_runtime(paths, code, prefix):
    tag = f"{code} · 运行状态"
    add(paths, f"{prefix}/health", "get", operation(
        "健康状态", tag,
        description="无需鉴权。返回设备、摄像机、视频源、推理、磁盘、时间、通知和信控状态。",
        public=True, parameters=[],
        responses={"200": success("HealthResponse", "健康状态")}))
    add(paths, f"{prefix}/preview", "get", operation(
        "获取单帧预览", tag,
        description="返回当前单帧图片。推荐使用 X-Token；浏览器图片标签也可使用 query token。",
        parameters=[CAMERA_PARAM, OVERLAY_PARAM],
        responses=standard_responses(response(
            "图片二进制", {"type": "string", "format": "binary"},
            "image/jpeg"))))
    add(paths, f"{prefix}/preview/stream", "get", operation(
        "获取 MJPEG 实时预览", tag,
        description="multipart/x-mixed-replace MJPEG；帧头包含 X-Frame-Seq 和 X-Frame-Age-Ms。",
        parameters=[CAMERA_PARAM, OVERLAY_PARAM,
                    query("token", "X-Token 无法设置时使用的查询令牌")],
        responses={
            "200": response(
                "MJPEG 视频流", {"type": "string", "format": "binary"},
                "multipart/x-mixed-replace"),
            "401": {"$ref": "#/components/responses/Unauthorized"},
            "404": {"$ref": "#/components/responses/NotFound"},
            "429": response("预览连接数已满", {"$ref": "#/components/schemas/ErrorResponse"}),
        }))
    add(paths, f"{prefix}/detections", "get", operation(
        "获取结构化检测结果", tag,
        description="检测框 box=[x,y,w,h] 为 0–1 归一化坐标；stale=true 时不应绘制旧框。",
        parameters=[CAMERA_PARAM],
        responses=standard_responses(success("DetectionResponse"))))
    add(paths, f"{prefix}/detect/image", "post", operation(
        "上传图片并立即检测", tag,
        description="公开接口。支持 JPEG/PNG/BMP/WebP，最大 20 MiB。",
        public=True,
        parameters=[header("X-Filename", "原始文件名，可选")],
        request_body=binary_body("待检测图片", 20 * 1024 * 1024),
        responses={
            "200": success("ImageDetectionResponse"),
            "400": {"$ref": "#/components/responses/BadRequest"},
            "404": {"$ref": "#/components/responses/NotFound"},
            "500": {"$ref": "#/components/responses/ServerError"},
        }))
    add(paths, f"{prefix}/stream", "get", operation(
        "订阅实时事件 SSE", tag,
        description="返回 text/event-stream；每条 data 为 Event JSON，约 15 秒发送 keepalive。",
        responses={
            "200": response(
                "SSE 事件流", {"type": "string"}, "text/event-stream"),
            "401": {"$ref": "#/components/responses/Unauthorized"},
        }))


def add_video_and_device(paths, code, prefix):
    tag = f"{code} · 视频与设备"
    add(paths, f"{prefix}/zones", "get", operation(
        "查询区域和场景参数", tag, parameters=[CAMERA_PARAM],
        responses=standard_responses(success("ZoneResponse"))))
    add(paths, f"{prefix}/zones", "put", operation(
        "整体保存区域", tag,
        description="完整 zones 数组整体覆盖；坐标归一化到 0–1。",
        parameters=[
            query("camera_id", "摄像机编号", required=True),
            query("scenario", "场景编号", {"type": "string",
                  "enum": [code]}, required=True),
        ],
        request_body=json_body({"$ref": "#/components/schemas/ZoneSaveBody"}),
        responses=standard_responses(
            success("ZoneResponse"), server_error=True)))
    add(paths, f"{prefix}/sources", "get", operation(
        "查询视频源", tag,
        description="需要 config/admin；返回的 URI 和凭据已脱敏。",
        parameters=[CAMERA_PARAM],
        responses=standard_responses(success("SourceListResponse"))))
    add(paths, f"{prefix}/sources", "put", operation(
        "连接、切换或断开视频源", tag,
        description="支持 RTSP、离线文件、none，以及主码流录像/子码流推理双流配置。",
        parameters=[
            query("camera_id", "摄像机编号", required=True),
            query("scenario", "场景编号", {"type": "string",
                  "enum": [code]}, required=True),
        ],
        request_body=json_body({"$ref": "#/components/schemas/SourceSaveBody"}),
        responses=standard_responses(
            success("SourceListResponse"), server_error=True)))
    add(paths, f"{prefix}/sources/upload", "post", operation(
        "上传离线测试视频", tag,
        description="需要 config/admin；最大 512 MiB。",
        parameters=[header("X-Filename", "文件名", required=True)],
        request_body=binary_body("视频文件", 513 * 1024 * 1024),
        responses=standard_responses(
            success("UploadResponse"), server_error=True)))
    add(paths, f"{prefix}/onvif/discover", "get", operation(
        "发现 ONVIF 摄像机", tag,
        description="返回本轮 WS-Discovery 收到并去重后的设备，不保证发现跨网段或关闭发现功能的设备。",
        parameters=[
            query("timeout_s", "发现超时秒数", {
                "type": "number", "minimum": 0.2, "maximum": 5, "default": 2}),
            query("interface", "发送发现报文的本地接口地址",
                  {"type": "string", "default": "0.0.0.0"}),
        ],
        responses=standard_responses(success("OnvifDiscoveryResponse"))))
    add(paths, f"{prefix}/onvif/probe", "post", operation(
        "探测 ONVIF 设备详情和流地址", tag,
        request_body=json_body({"$ref": "#/components/schemas/OnvifProbeBody"}),
        responses=standard_responses(success("OnvifProbeResponse"))))
    add(paths, f"{prefix}/cameras", "get", operation(
        "查询摄像机点位台账", tag, parameters=[CAMERA_PARAM],
        responses=standard_responses(success("CameraAssetResponse"))))
    add(paths, f"{prefix}/cameras", "put", operation(
        "维护摄像机点位台账", tag,
        parameters=[query("camera_id", "摄像机编号", required=True)],
        request_body=json_body({"$ref": "#/components/schemas/CameraAssetSaveBody"}),
        responses=standard_responses(success("CameraAssetResponse"))))


def add_models(paths, code, prefix):
    tag = f"{code} · 模型"
    add(paths, f"{prefix}/models", "get", operation(
        "查询当前及可用检测模型", tag, parameters=[CAMERA_PARAM],
        responses=standard_responses(success("ModelResponse"))))
    add(paths, f"{prefix}/models", "put", operation(
        "热切换检测模型", tag,
        parameters=[CAMERA_PARAM],
        request_body=json_body({"$ref": "#/components/schemas/ModelSaveBody"}),
        responses=standard_responses(success("ModelResponse"), server_error=True)))
    add(paths, f"{prefix}/reload", "post", operation(
        "按 OpenStore role 重新加载模型", tag,
        description="runtimePath 为空时从 current-roles.json 解析当前启用模型。",
        request_body=json_body({"$ref": "#/components/schemas/ReloadBody"}),
        responses=standard_responses(success("ReloadResponse"), server_error=True)))
    if code == "F02":
        add(paths, f"{prefix}/models/pose", "get", operation(
            "查询 F02 姿态模型", tag, parameters=[CAMERA_PARAM],
            responses=standard_responses(success("PoseModelResponse"))))
        add(paths, f"{prefix}/models/pose", "put", operation(
            "热切换 F02 姿态模型", tag, parameters=[CAMERA_PARAM],
            request_body=json_body({"$ref": "#/components/schemas/PoseModelSaveBody"}),
            responses=standard_responses(
                success("PoseModelResponse"), server_error=True)))


def add_events(paths, code, prefix):
    tag = f"{code} · 事件与证据"
    add(paths, f"{prefix}/events", "get", operation(
        "分页查询事件", tag, parameters=event_query_parameters(),
        responses=standard_responses(success("EventPage"))))
    add(paths, f"{prefix}/events/{{event_id}}", "get", operation(
        "查询事件详情", tag,
        parameters=[path_param("event_id", "事件 ID")],
        responses=standard_responses(success("EventResponse"))))
    if code == "F01":
        add(paths, f"{prefix}/events/{{event_id}}/snapshot", "get", operation(
            "查看事件脱敏快照", tag,
            parameters=[path_param("event_id", "事件 ID")],
            responses=standard_responses(response(
                "PNG 快照", {"type": "string", "format": "binary"}, "image/png"))))
    if code == "F02":
        evidence_description = (
            "不带 evidence_id/stage 时返回所选 variant 的录像 manifest JSON。"
            "指定 evidence_id（或兼容参数 stage）时 reason 必填并返回证据二进制。"
            "variant 默认 privacy；raw 仅 admin。")
        evidence_parameters = [
            path_param("event_id", "事件 ID"),
            query("evidence_id", "manifest 中的证据 ID；与 stage 二选一"),
            query("stage", "兼容旧调用的证据阶段"),
            query("variant", "证据版本", {"type": "string",
                  "enum": ["privacy", "raw"], "default": "privacy"}),
            query("reason", "播放理由；读取具体文件时必填"),
        ]
        evidence_success = {
            "description": "manifest JSON 或证据二进制",
            "content": {
                "application/json": {
                    "schema": {
                        "$ref": "#/components/schemas/EvidenceManifestResponse"}},
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}},
            },
            "headers": {},
        }
    else:
        evidence_description = "按阶段返回脱敏图片或录像；reason 必填并写入审计。"
        evidence_parameters = [
            path_param("event_id", "事件 ID"),
            query("stage", "证据阶段"),
            query("reason", "查看理由", required=True),
        ]
        evidence_success = response(
            "图片或录像二进制",
            {"type": "string", "format": "binary"},
            "application/octet-stream")
    add(paths, f"{prefix}/events/{{event_id}}/evidence", "get", operation(
        "查看事件证据", tag,
        description=evidence_description,
        parameters=evidence_parameters,
        responses=standard_responses(
            evidence_success, conflict=True)))
    export_parameters = [
        path_param("event_id", "事件 ID"),
        query("reason", "导出理由，必填", required=True),
    ]
    export_description = "返回 ZIP；导出理由写入审计。"
    if code == "F02":
        export_parameters.append(query(
            "variant", "导出版本；raw 仅 admin",
            {"type": "string", "enum": ["privacy", "raw"],
             "default": "privacy"}))
        export_description += "默认导出 privacy；raw 仅 admin。"
    add(paths, f"{prefix}/events/{{event_id}}/export", "get", operation(
        "导出事件证据 ZIP", tag,
        description=export_description,
        parameters=export_parameters,
        responses=standard_responses(response(
            "ZIP 文件", {"type": "string", "format": "binary"},
            "application/zip"), conflict=True)))
    add(paths, f"{prefix}/events/{{event_id}}/ack", "post", operation(
        "人工处置事件", tag,
        parameters=[path_param("event_id", "事件 ID")],
        request_body=json_body({"$ref": "#/components/schemas/EventAckBody"}),
        responses=standard_responses(success("EventResponse"))))
    add(paths, f"{prefix}/events/{{event_id}}/notifications", "get", operation(
        "查询事件通知记录", tag,
        parameters=[
            path_param("event_id", "事件 ID"),
            query("limit", "最大返回条数",
                  {"type": "integer", "default": 50}),
        ],
        responses=standard_responses(success("NotificationResponse"))))


def add_config(paths, code, prefix):
    tag = f"{code} · 配置与审批"
    add(paths, f"{prefix}/config", "get", operation(
        "查询当前运行配置摘要", tag,
        responses=standard_responses(success("ConfigResponse"))))
    add(paths, f"{prefix}/config/draft", "get", operation(
        "查询配置草稿", tag,
        responses=standard_responses(success("ConfigDraftResponse"))))
    add(paths, f"{prefix}/config/draft", "put", operation(
        "保存并校验配置草稿", tag,
        description="可直接提交完整配置，也可使用 payload 包装；保存草稿不会自动发布。",
        request_body=json_body({"type": "object", "additionalProperties": True}),
        responses=standard_responses(
            success("ApiSuccess"), conflict=True)))
    add(paths, f"{prefix}/config/versions", "get", operation(
        "查询配置版本", tag,
        responses=standard_responses(success("ConfigVersionsResponse"))))
    add(paths, f"{prefix}/config/import/preview", "post", operation(
        "预览导入配置差异", tag,
        description="校验摄像机映射、场景和区域绑定，仅生成预览，不写草稿。",
        request_body=json_body({"$ref": "#/components/schemas/ConfigImportPreviewBody"}),
        responses=standard_responses(
            success("ConfigImportPreviewResponse"), conflict=True)))
    add(paths, f"{prefix}/config/import/apply", "post", operation(
        "将已预览配置写入草稿", tag,
        request_body=json_body({"$ref": "#/components/schemas/ConfigImportApplyBody"}),
        responses=standard_responses(success("ApiSuccess"), conflict=True)))
    add(paths, f"{prefix}/config/copy", "post", operation(
        "复制同场景点位配置", tag,
        description="复制 zones/params 到目标点位草稿，不自动发布，并要求重新标定区域。",
        request_body=json_body({"$ref": "#/components/schemas/ConfigCopyBody"}),
        responses=standard_responses(success("ApiSuccess"), conflict=True)))
    add(paths, f"{prefix}/config/approval/submit", "post", operation(
        "提交当前草稿审批", tag,
        request_body=json_body({"type": "object", "properties": {}}, {}, False),
        responses=standard_responses(success("ApprovalResponse"), conflict=True)))
    add(paths, f"{prefix}/config/approvals", "get", operation(
        "查询审批单", tag,
        parameters=[query("status", "按审批状态筛选")],
        responses=standard_responses(success("ApprovalListResponse"))))
    for action, summary in (("approve", "审批通过"), ("reject", "驳回审批")):
        body = (
            json_body({"type": "object", "properties": {
                "reason": {"type": "string", "description": "驳回原因"}}})
            if action == "reject"
            else json_body({"type": "object", "properties": {}}, {}, False)
        )
        add(paths, f"{prefix}/config/approval/{{approval_id}}/{action}", "post",
            operation(
                summary, tag,
                parameters=[path_param("approval_id", "审批单 ID")],
                request_body=body,
                responses=standard_responses(
                    success("ApprovalResponse"), conflict=True)))
    add(paths, f"{prefix}/config/publish", "post", operation(
        "发布已审批草稿", tag,
        description="仅 admin。发布和热加载全部成功后才消费审批；相同 approval_id 成功重试返回 idempotent=true。",
        request_body=json_body({"$ref": "#/components/schemas/ConfigPublishBody"}),
        responses=standard_responses(success("ApiSuccess"), conflict=True)))
    add(paths, f"{prefix}/config/rollback", "post", operation(
        "回滚配置版本", tag,
        request_body=json_body({"$ref": "#/components/schemas/ConfigRollbackBody"}),
        responses=standard_responses(success("ApiSuccess"), conflict=True)))
    add(paths, f"{prefix}/templates", "get", operation(
        "查询场景模板", tag,
        responses=standard_responses(success("TemplateListResponse"))))
    add(paths, f"{prefix}/templates/{{template_id}}", "get", operation(
        "查询模板详情", tag,
        parameters=[path_param("template_id", "模板 ID")],
        responses=standard_responses(success("TemplateResponse"))))
    add(paths, f"{prefix}/templates/{{template_id}}/apply", "post", operation(
        "将模板套用到点位草稿", tag,
        parameters=[path_param("template_id", "模板 ID")],
        request_body=json_body({"$ref": "#/components/schemas/TemplateApplyBody"}),
        responses=standard_responses(success("ApiSuccess"))))
    add(paths, f"{prefix}/replay/run", "post", operation(
        "创建隔离录像回放任务", tag,
        description="回放使用独立临时数据目录，不写在线事件、通知、证据或真实信控。",
        request_body=json_body({"$ref": "#/components/schemas/ReplayRunBody"}),
        responses={
            "202": success("ReplayJobResponse", "任务已创建"),
            "400": {"$ref": "#/components/responses/BadRequest"},
            "401": {"$ref": "#/components/responses/Unauthorized"},
            "403": {"$ref": "#/components/responses/Forbidden"},
            "404": {"$ref": "#/components/responses/NotFound"},
        }))
    add(paths, f"{prefix}/replay/{{job_id}}", "get", operation(
        "查询隔离回放任务", tag,
        parameters=[path_param("job_id", "回放任务 ID")],
        responses=standard_responses(success("ReplayJobResponse"))))


def add_signal_and_audit(paths, code, prefix):
    tag = f"{code} · 信控与审计"
    add(paths, f"{prefix}/signal/readback", "get", operation(
        "查询信控回读", tag,
        parameters=[query("junction_id", "路口编号")],
        responses=standard_responses(success("SignalReadbackResponse"))))
    add(paths, f"{prefix}/signal/requests", "get", operation(
        "分页查询信控请求与回执", tag,
        parameters=[
            query("request_id", "请求 ID"),
            query("junction_id", "路口编号"),
            query("approach_id", "进口编号"),
            query("status", "请求状态"),
            query("page", "页码", {"type": "integer", "minimum": 1, "default": 1}),
            query("page_size", "每页条数", {
                "type": "integer", "minimum": 1, "maximum": 200, "default": 50}),
        ],
        responses=standard_responses(success("SignalRequestPage"))))
    add(paths, f"{prefix}/signal/mode", "put", operation(
        "切换信控安全模式", tag,
        description="仅 config/admin；off/shadow/sim 均不提供通用灯色控制。",
        request_body=json_body({"$ref": "#/components/schemas/SignalModeBody"}),
        responses=standard_responses(success("SignalModeResponse"))))
    add(paths, f"{prefix}/audit", "get", operation(
        "查询操作审计", tag,
        parameters=[query("limit", "最大返回条数", {
            "type": "integer", "minimum": 1, "maximum": 1000, "default": 100})],
        responses=standard_responses(success("AuditResponse"))))
    add(paths, f"{prefix}/audit/export", "get", operation(
        "导出操作审计 JSONL", tag,
        responses=standard_responses(response(
            "JSONL 文件", {"type": "string", "format": "binary"},
            "application/x-ndjson"))))


def add_scene_specific(paths, code, prefix):
    tag = f"{code} · 场景专属"
    if code == "F01":
        add(paths, f"{prefix}/thresholds", "get", operation(
            "查询 F01 聚集门限", tag, parameters=[CAMERA_PARAM],
            responses=standard_responses(success("ThresholdResponse"))))
        add(paths, f"{prefix}/thresholds", "put", operation(
            "修改 F01 聚集门限", tag,
            parameters=[
                query("camera_id", "摄像机编号", required=True),
                query("scenario", "固定 F01", {
                    "type": "string", "enum": ["F01"], "default": "F01"}),
            ],
            request_body=json_body({"$ref": "#/components/schemas/F01ThresholdBody"}),
            responses=standard_responses(
                success("ThresholdResponse"), server_error=True)))
    elif code == "F03":
        add(paths, f"{prefix}/f03/status", "get", operation(
            "查询 F03 护学运行状态", tag,
            description="warning_active 为规则期望；warning_requested 当前为期望镜像；实际黄闪以 warning_output_* 和 signal 回读为准。",
            parameters=[CAMERA_PARAM],
            responses=standard_responses(success("F03StatusResponse"))))
        add(paths, f"{prefix}/f03/thresholds", "get", operation(
            "查询 F03 过街门限", tag, parameters=[CAMERA_PARAM],
            responses=standard_responses(success("F03ThresholdResponse"))))
        add(paths, f"{prefix}/f03/thresholds", "put", operation(
            "修改 F03 过街门限", tag,
            description="扁平对象，可部分更新；更新后立即热生效并清空旧累计计时。",
            parameters=[query("camera_id", "摄像机编号", required=True)],
            request_body=json_body({"$ref": "#/components/schemas/F03ThresholdBody"}),
            responses=standard_responses(
                success("F03ThresholdResponse"), server_error=True)))
        add(paths, f"{prefix}/f03/calendar", "get", operation(
            "查询 F03 学校作息日历", tag, parameters=[CAMERA_PARAM],
            responses=standard_responses(success("F03CalendarResponse"))))
        add(paths, f"{prefix}/f03/calendar", "put", operation(
            "完整替换 F03 学校作息日历", tag,
            description="完整替换，不是 PATCH；支持直接提交日历或使用 calendar 包装。",
            parameters=[query("camera_id", "摄像机编号", required=True)],
            request_body=json_body({"$ref": "#/components/schemas/F03CalendarBody"}),
            responses=standard_responses(
                success("F03CalendarResponse"), server_error=True)))
        add(paths, f"{prefix}/f03/manual-crossing", "post", operation(
            "人工请求或撤销过街", tag,
            description="需要 config/admin。HTTP 200 不代表已获得服务，应读取 receipt.status。",
            parameters=[CAMERA_PARAM],
            request_body=json_body({"$ref": "#/components/schemas/ManualCrossingBody"}),
            responses=standard_responses(success("ManualCrossingResponse"))))
        add(paths, f"{prefix}/f03/takeover", "post", operation(
            "启用或关闭人工接管", tag,
            description="需要 config/admin；人工接管优先，不直接切换现场灯色。",
            parameters=[CAMERA_PARAM],
            request_body=json_body({"$ref": "#/components/schemas/TakeoverBody"}),
            responses=standard_responses(success("TakeoverResponse"))))


def schemas():
    string_map = {"type": "object", "additionalProperties": True}
    return {
        "ApiSuccess": {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {
                "ok": {"type": "boolean", "example": True},
                "data": {},
            },
        },
        "ErrorResponse": {
            "type": "object",
            "required": ["ok", "error"],
            "properties": {
                "ok": {"type": "boolean", "example": False},
                "error": {
                    "type": "object",
                    "required": ["code", "msg"],
                    "properties": {
                        "code": {"type": "string", "example": "E_BAD_REQUEST"},
                        "msg": {"type": "string", "example": "invalid_request"},
                    },
                },
            },
        },
        "HealthResponse": {
            "allOf": [
                {"$ref": "#/components/schemas/ApiSuccess"},
                {"type": "object", "properties": {"data": {
                    "type": "object",
                    "properties": {
                        "device": string_map,
                        "cameras": string_map,
                        "sources": {"type": "array", "items": string_map},
                        "counts": string_map,
                        "time": string_map,
                        "signal": string_map,
                    },
                }}},
            ],
        },
        "Detection": {
            "type": "object",
            "properties": {
                "class": {"type": "string", "example": "person"},
                "label": {"type": "string", "example": "人员"},
                "confidence": {"type": "number", "format": "float", "example": 0.91},
                "box": {
                    "type": "array", "minItems": 4, "maxItems": 4,
                    "items": {"type": "number", "format": "float"},
                    "example": [0.31, 0.25, 0.08, 0.20],
                },
            },
        },
        "DetectionResponse": {
            "allOf": [
                {"$ref": "#/components/schemas/ApiSuccess"},
                {"type": "object", "properties": {"data": {
                    "type": "object",
                    "properties": {
                        "camera_id": {"type": "string"},
                        "width": {"type": "integer"},
                        "height": {"type": "integer"},
                        "source_ts": {"type": "string", "format": "date-time"},
                        "inference_ms": {"type": "number"},
                        "model_version": {"type": "string"},
                        "detections": {"type": "array", "items": {
                            "$ref": "#/components/schemas/Detection"}},
                        "age_ms": {"type": "number"},
                        "stale": {"type": "boolean"},
                    },
                }}},
            ],
        },
        "ImageDetectionResponse": {
            "allOf": [
                {"$ref": "#/components/schemas/DetectionResponse"},
                {"type": "object", "properties": {"data": {
                    "type": "object",
                    "properties": {
                        "filename": {"type": "string"},
                        "count": {"type": "integer"},
                        "person_count": {"type": "integer"},
                        "vehicle_count": {"type": "integer"},
                        "non_motor_count": {"type": "integer"},
                    },
                }}},
            ],
        },
        "Zone": {
            "type": "object",
            "required": ["zone_id", "kind", "points"],
            "properties": {
                "zone_id": {"type": "string"},
                "kind": {"type": "string", "enum": [
                    "polygon", "rect", "band", "line"]},
                "points": {"type": "array", "items": {
                    "type": "array", "minItems": 2, "maxItems": 2,
                    "items": {"type": "number"}}},
                "attrs": string_map,
            },
        },
        "ZoneSaveBody": {
            "type": "object", "required": ["zones"],
            "properties": {"zones": {"type": "array", "items": {
                "$ref": "#/components/schemas/Zone"}}},
        },
        "ZoneResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "SourceSaveBody": {
            "type": "object",
            "required": ["source"],
            "properties": {
                "source": {"type": "string", "enum": ["rtsp", "file", "none"]},
                "uri": {"type": "string"},
                "username": {"type": "string", "writeOnly": True},
                "password": {"type": "string", "format": "password", "writeOnly": True},
                "credential_ref": {"type": "string"},
                "width": {"type": "integer", "minimum": 0},
                "height": {"type": "integer", "minimum": 0},
                "fps": {"type": "number", "minimum": 0},
                "inference_stream": string_map,
                "record_stream": string_map,
                "asset": string_map,
            },
        },
        "SourceListResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "UploadResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "OnvifDiscoveryResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "OnvifProbeBody": {
            "type": "object", "required": ["endpoint"],
            "properties": {
                "endpoint": {"type": "string"},
                "username": {"type": "string"},
                "password": {"type": "string", "format": "password"},
            },
        },
        "OnvifProbeResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "CameraAssetSaveBody": {
            "type": "object",
            "properties": {
                "asset": string_map,
                "installation_height": {"type": "number"},
                "orientation": {"type": "string"},
                "field_of_view": {"type": "string"},
                "occlusion": {"type": "string"},
                "permissions": {"type": "string"},
                "night_available": {"type": "boolean"},
                "vendor": {"type": "string"},
                "model": {"type": "string"},
                "serial_number": {"type": "string"},
                "maintenance": {"type": "string"},
            },
        },
        "CameraAssetResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "ModelSaveBody": {
            "type": "object",
            "properties": {
                "backend": {"type": "string", "example": "onnx"},
                "path": {"type": "string", "description": "板端绝对 ONNX 路径"},
                "input_size": {"type": "integer", "example": 640},
                "threads": {"type": "integer", "minimum": 1, "maximum": 64},
                "conf": {"type": "number", "minimum": 0, "maximum": 1},
                "iou": {"type": "number", "minimum": 0, "maximum": 1},
                "persist": {"type": "boolean", "default": True},
            },
        },
        "ModelResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "ReloadBody": {
            "type": "object", "required": ["role"],
            "properties": {
                "role": {"type": "string", "example": "cv-yolo-f02"},
                "version": {"type": "string"},
                "runtimePath": {"type": "string"},
            },
        },
        "ReloadResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "PoseModelSaveBody": {
            "type": "object", "required": ["path"],
            "properties": {
                "backend": {"type": "string", "enum": [
                    "onnxruntime", "onnx", "auto"]},
                "path": {"type": "string"},
                "threads": {"type": "integer", "minimum": 1, "maximum": 64},
                "crop_margin": {"type": "number", "minimum": 1, "maximum": 2},
                "conf": {"type": "number", "minimum": 0, "maximum": 1},
                "min_box_px": {"type": "integer", "minimum": 16, "maximum": 4096},
                "sample_interval_s": {"type": "number", "minimum": 0.05, "maximum": 10},
                "max_samples_per_track": {"type": "integer", "minimum": 1, "maximum": 20},
                "cache_ttl_s": {"type": "number", "minimum": 0.1, "maximum": 30},
                "required_lower_body_points": {
                    "type": "integer", "minimum": 1, "maximum": 6},
                "persist": {"type": "boolean", "default": True},
            },
        },
        "PoseModelResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "Event": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string"},
                "site_id": {"type": "string"},
                "camera_id": {"type": "string"},
                "scenario": {"type": "string"},
                "stage": {"type": "string", "enum": [
                    "new", "escalated", "recovered", "closed"]},
                "severity": {"type": "string", "enum": [
                    "info", "warn", "critical"]},
                "event_time": {"type": "string", "format": "date-time"},
                "rule_version": {"type": "string"},
                "model_version": {"type": "string"},
                "zone_id": {"type": "string"},
                "count": {"type": "integer"},
                "peak": {"type": "integer"},
                "quality": string_map,
                "evidence_ref": {"type": "string"},
                "detail": string_map,
                "ack_by": {"type": "string"},
                "ack_note": {"type": "string"},
                "status_version": {"type": "integer"},
                "disposition_status": {"type": "string"},
            },
        },
        "EventPage": {
            "allOf": [
                {"$ref": "#/components/schemas/ApiSuccess"},
                {"type": "object", "properties": {"data": {
                    "type": "object",
                    "properties": {
                        "total": {"type": "integer"},
                        "page": {"type": "integer"},
                        "page_size": {"type": "integer"},
                        "total_pages": {"type": "integer"},
                        "items": {"type": "array", "items": {
                            "$ref": "#/components/schemas/Event"}},
                    },
                }}},
            ],
        },
        "EventResponse": {
            "allOf": [
                {"$ref": "#/components/schemas/ApiSuccess"},
                {"type": "object", "properties": {"data": {
                    "$ref": "#/components/schemas/Event"}}},
            ],
        },
        "EventAckBody": {
            "type": "object",
            "properties": {
                "by": {"type": "string"},
                "note": {"type": "string"},
                "result": {"type": "string", "enum": ["ack", "reject"],
                           "default": "ack"},
            },
        },
        "EvidenceClip": {
            "type": "object",
            "properties": {
                "evidence_id": {"type": "string"},
                "variant": {"type": "string", "enum": ["privacy", "raw"]},
                "stage": {"type": "string"},
                "kind": {"type": "string", "enum": ["clip"]},
                "status": {"type": "string", "enum": [
                    "pending", "ready", "truncated", "missing"]},
                "sha256": {"type": "string"},
                "start_offset_s": {"type": "number"},
                "end_offset_s": {"type": "number"},
                "start": {"type": "string", "format": "date-time"},
                "end": {"type": "string", "format": "date-time"},
                "actual_start": {"type": "string", "format": "date-time"},
                "actual_end": {"type": "string", "format": "date-time"},
                "duration_s": {"type": "number"},
                "truncated": {"type": "boolean"},
                "privacy_processed": {"type": "boolean"},
                "privacy_applied": {"type": "boolean"},
                "url": {"type": "string"},
                "reason_required": {"type": "boolean"},
                "error": {"type": "string"},
            },
        },
        "EvidenceManifestResponse": {
            "allOf": [
                {"$ref": "#/components/schemas/ApiSuccess"},
                {"type": "object", "properties": {"data": {
                    "type": "object",
                    "properties": {
                        "event_id": {"type": "string"},
                        "clips": {"type": "array", "items": {
                            "$ref": "#/components/schemas/EvidenceClip"}},
                        "quality": {"type": "string", "enum": ["ok", "degraded"]},
                        "event_quality": string_map,
                        "reason_required": {"type": "boolean"},
                    },
                }}},
            ],
        },
        "NotificationResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "ConfigResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "ConfigDraftResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "ConfigVersionsResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "ConfigImportPreviewBody": {
            "type": "object", "required": ["payload"],
            "properties": {
                "payload": {"type": "object", "additionalProperties": True},
                "camera_mapping": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                },
            },
        },
        "ConfigImportPreviewResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "ConfigImportApplyBody": {
            "type": "object", "required": ["preview_id"],
            "properties": {"preview_id": {"type": "string"}},
        },
        "ConfigCopyBody": {
            "type": "object",
            "required": ["scenario", "source_camera_id", "target_camera_id"],
            "properties": {
                "scenario": {"type": "string", "enum": ["F01", "F02", "F03"]},
                "source_camera_id": {"type": "string"},
                "target_camera_id": {"type": "string"},
                "include_calendar": {"type": "boolean", "description":
                    "兼容字段；F03 复制时始终保留目标日历"},
            },
        },
        "ApprovalResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "ApprovalListResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "ConfigPublishBody": {
            "type": "object", "required": ["approval_id"],
            "properties": {
                "approval_id": {"type": "string"},
                "operator": {"type": "string", "description":
                    "审计展示字段，不替代 X-Token 身份"},
            },
        },
        "ConfigRollbackBody": {
            "type": "object", "required": ["version"],
            "properties": {
                "version": {"type": "string"},
                "operator": {"type": "string"},
            },
        },
        "TemplateListResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "TemplateResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "TemplateApplyBody": {
            "type": "object", "required": ["camera_id"],
            "properties": {"camera_id": {"type": "string"}},
        },
        "ReplayRunBody": {
            "type": "object",
            "required": ["camera_id", "scenario", "source"],
            "properties": {
                "camera_id": {"type": "string"},
                "scenario": {"type": "string", "enum": ["F01", "F02", "F03"]},
                "source": {
                    "type": "object", "required": ["type", "path"],
                    "properties": {
                        "type": {"type": "string", "enum": ["file"]},
                        "path": {"type": "string"},
                    },
                },
                "config_ref": {"type": "string", "default": "draft"},
                "max_frames": {
                    "type": "integer", "minimum": 0, "maximum": 1000000},
            },
        },
        "ReplayJobResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "SignalReadbackResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "SignalRequestPage": {"$ref": "#/components/schemas/ApiSuccess"},
        "SignalModeBody": {
            "type": "object", "required": ["mode"],
            "properties": {
                "mode": {"type": "string", "enum": ["off", "shadow", "sim"]},
                "reason": {"type": "string"},
            },
        },
        "SignalModeResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "AuditResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "ThresholdResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "F01ThresholdBody": {
            "type": "object",
            "properties": {
                name: {"type": "number", "minimum": 0}
                for name in (
                    "warn_n", "warn_s", "esc_n", "esc_s", "rec_n", "rec_s",
                    "queue_warn_n", "queue_warn_s", "queue_esc_n", "queue_esc_s",
                    "queue_rec_n", "queue_rec_s")
            },
        },
        "F03ThresholdBody": {
            "type": "object",
            "properties": {
                "req_n": {"type": "integer", "minimum": 1, "maximum": 10000},
                "req_s": {"type": "number", "minimum": 0, "maximum": 86400},
                "esc_n": {"type": "integer", "minimum": 1, "maximum": 10000},
                "esc_s": {"type": "number", "minimum": 0, "maximum": 86400},
            },
            "minProperties": 1,
        },
        "F03ThresholdResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "F03CalendarBody": {
            "type": "object",
            "properties": {
                "timezone": {"type": "string", "example": "Asia/Shanghai"},
                "workdays": {"type": "array", "items": {
                    "type": "integer", "minimum": 1, "maximum": 7}},
                "holidays": {"type": "array", "items": {
                    "type": "string", "format": "date"}},
                "temporary_school_days": {"type": "array", "items": {
                    "type": "string", "format": "date"}},
                "periods": {"type": "array", "items": string_map},
                "date_overrides": {"type": "array", "items": string_map},
                "calendar": string_map,
            },
        },
        "F03CalendarResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "F03StatusResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "ManualCrossingBody": {
            "type": "object", "required": ["operator"],
            "properties": {
                "camera_id": {"type": "string"},
                "action": {"type": "string", "enum": ["request", "cancel"],
                           "default": "request"},
                "operator": {"type": "string", "maxLength": 64},
                "ttl_s": {"type": "number", "minimum": 1, "maximum": 120},
                "note": {"type": "string", "maxLength": 500},
            },
        },
        "ManualCrossingResponse": {"$ref": "#/components/schemas/ApiSuccess"},
        "TakeoverBody": {
            "type": "object", "required": ["active", "operator"],
            "properties": {
                "camera_id": {"type": "string"},
                "active": {"type": "boolean"},
                "operator": {"type": "string", "maxLength": 64},
                "note": {"type": "string", "maxLength": 500},
            },
        },
        "TakeoverResponse": {"$ref": "#/components/schemas/ApiSuccess"},
    }


def build():
    paths = {}
    tags = []
    for code, prefix, label in (
        ("F01", "/f01-api", "人员聚集"),
        ("F02", "/f02-api", "护栏翻越"),
        ("F03", "/f03-api", "护学让行"),
    ):
        for group in ("运行状态", "视频与设备", "模型", "事件与证据",
                      "配置与审批", "信控与审计", "场景专属"):
            tags.append({"name": f"{code} · {group}",
                         "description": f"{code} {label}：{group}"})
        add_runtime(paths, code, prefix)
        add_video_and_device(paths, code, prefix)
        add_models(paths, code, prefix)
        add_events(paths, code, prefix)
        add_config(paths, code, prefix)
        add_signal_and_audit(paths, code, prefix)
        add_scene_specific(paths, code, prefix)
    return {
        "openapi": "3.0.1",
        "info": {
            "title": "F01/F02/F03 公安视频智能分析 API",
            "description": (
                "F01 人员聚集、F02 护栏翻越、F03 护学让行全部对接接口。\n"
                "- 浏览器/Nginx 路径：`/f01-api/*`、`/f02-api/*`、`/f03-api/*`。\n"
                "- 分析服务上游路径均为 `/api/*`，默认端口依次为 18101/18102/18103。\n"
                "- JSON 成功：`{\"ok\":true,\"data\":...}`。\n"
                "- JSON 失败：`{\"ok\":false,\"error\":{\"code\":\"E_...\",\"msg\":\"...\"}}`。\n"
                "- 受保护接口使用 Header `X-Token`；实现也兼容 query `token`，但除浏览器流外不推荐。\n"
                "- 默认演示令牌：demo-duty-token、demo-config-token、demo-admin-token、demo-traffic-token。\n"
                "- 本规范以当前实际代码为准。GB/T 28181-2022 网关不在当前实现范围。"
            ),
            "version": "1.0.0",
            "contact": {"name": "K3 公安视频智能分析项目"},
        },
        "tags": tags,
        "paths": paths,
        "components": {
            "schemas": schemas(),
            "responses": {
                "BadRequest": response(
                    "请求参数或状态非法",
                    {"$ref": "#/components/schemas/ErrorResponse"}),
                "Unauthorized": response(
                    "令牌缺失、非法或已失效",
                    {"$ref": "#/components/schemas/ErrorResponse"}),
                "Forbidden": response(
                    "令牌有效但角色权限不足",
                    {"$ref": "#/components/schemas/ErrorResponse"}),
                "NotFound": response(
                    "资源、路由或运行能力不存在",
                    {"$ref": "#/components/schemas/ErrorResponse"}),
                "Conflict": response(
                    "配置、审批或证据状态冲突",
                    {"$ref": "#/components/schemas/ErrorResponse"}),
                "ServerError": response(
                    "内部处理、模型切换或配置写入失败",
                    {"$ref": "#/components/schemas/ErrorResponse"}),
            },
            "securitySchemes": {
                "xToken": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-Token",
                    "description": (
                        "站点令牌。常用演示值：demo-duty-token、"
                        "demo-config-token、demo-admin-token、demo-traffic-token。"),
                },
            },
        },
        "servers": [],
        "security": [{"xToken": []}],
    }


def main():
    document = build()
    OUTPUT.write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(f"generated {OUTPUT} ({len(document['paths'])} paths)")


if __name__ == "__main__":
    main()
