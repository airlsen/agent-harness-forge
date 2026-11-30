from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.database import get_session
from ..models.registry import McpServer
from ..services.mcp_service import editable_view, import_servers, public_view, test_server, update_server
from ..services.plugin_service import (
    MAX_ARCHIVE_BYTES,
    import_archive,
    list_plugins,
    plugin_detail,
    plugin_usage_counts,
    review_release,
    record_test,
    set_default_release,
    set_release_enabled,
)
from ..services.runner_client import runner_client
from ..models.registry import PluginRegistry
from ..services.settings_service import list_connections
from ..services.space_service import catalog_tool_states, current_space, tool_states, visible_filter
from ..utils.response import ResponseUtil

router = APIRouter()


@router.get("/tools")
async def tools(db: AsyncSession = Depends(get_session), space_id: int | None = Depends(current_space)):
    # 基础工具清单 + 当前空间是否开启、执行策略是否允许（available = 两者都满足）
    return ResponseUtil.ok(
        {"items": await tool_states(db, space_id), "catalogItems": await catalog_tool_states(db, space_id)}
    )


@router.get("/plugins")
async def plugins(db: AsyncSession = Depends(get_session), space_id: int | None = Depends(current_space)):
    items, submissions = await list_plugins(db, space_id)
    return ResponseUtil.ok(
        {"items": items, "submissions": submissions, "usageCounts": await plugin_usage_counts(db)}
    )


@router.get("/plugins/{plugin_id}")
async def plugin_releases(plugin_id: str, request: Request, db: AsyncSession = Depends(get_session)):
    return ResponseUtil.ok(await plugin_detail(db, plugin_id, request.state.user.id))


class PluginReview(BaseModel):
    action: str = Field(pattern="^(approved|rejected)$")
    note: str = Field(default="", max_length=1024)


class PluginEnabled(BaseModel):
    enabled: bool


class PluginTest(BaseModel):
    tool: str
    arguments: dict = Field(default_factory=dict)


@router.post("/plugins/{release_id}/test")
async def plugin_test(release_id: int, payload: PluginTest, db: AsyncSession = Depends(get_session)):
    row = await db.get(PluginRegistry, release_id)
    if not row:
        raise HTTPException(404, "插件版本不存在")
    if row.runtime != "forge-remote-worker-v1":
        raise HTTPException(422, "只有远程 Worker 插件支持在线试运行")
    tool = next((item for item in row.tools_json if item.get("name") == payload.tool), None)
    if not tool or tool.get("permission") != "read":
        raise HTTPException(422, "请选择已声明的只读工具试运行")
    binding = {
        "package": row.plugin_id,
        "version": row.version,
        "artifactHash": row.artifact_hash,
        "runtime": row.runtime,
        "execution": row.execution_json,
        "tools": [tool],
    }
    try:
        result = await runner_client.call(
            "POST",
            "/v1/plugins/test",
            {
                "binding": binding,
                "tool": payload.tool,
                "arguments": payload.arguments,
            },
        )
    except HTTPException as error:
        await record_test(db, row, str(error.detail))
        raise
    await record_test(db, row)
    return ResponseUtil.ok(result)


@router.post("/plugins/{release_id}/default")
async def plugin_default(release_id: int, db: AsyncSession = Depends(get_session)):
    return ResponseUtil.ok(await set_default_release(db, release_id))


@router.post("/plugins/upload")
async def plugin_upload(
    filename: str,
    request: Request,
    db: AsyncSession = Depends(get_session),
    space_id: int | None = Depends(current_space),
):
    # 原始 ZIP 直传，避免把二进制塞入 JSON/Base64；不会在控制面执行其中代码。
    declared_size = request.headers.get("content-length")
    if declared_size and declared_size.isdigit() and int(declared_size) > MAX_ARCHIVE_BYTES:
        raise HTTPException(413, "插件包超过 5 MB 限制")
    raw = await request.body()
    return ResponseUtil.ok(await import_archive(db, filename, raw, space_id))


@router.post("/plugins/{release_id}/review")
async def plugin_review(release_id: int, payload: PluginReview, db: AsyncSession = Depends(get_session)):
    return ResponseUtil.ok(await review_release(db, release_id, payload.action, payload.note))


@router.patch("/plugins/{release_id}")
async def plugin_enable(release_id: int, payload: PluginEnabled, db: AsyncSession = Depends(get_session)):
    return ResponseUtil.ok(await set_release_enabled(db, release_id, payload.enabled))


class McpImport(BaseModel):
    config: dict


class McpEnable(BaseModel):
    enabled: bool


class McpUpdate(BaseModel):
    config: dict
    credential_action: str = Field(pattern="^(keep|replace|clear)$")


@router.get("/mcp-servers")
async def mcp_servers(db: AsyncSession = Depends(get_session), space_id: int | None = Depends(current_space)):
    # 只列当前空间和公共空间的 MCP 服务
    rows = (
        await db.scalars(
            select(McpServer).where(visible_filter(McpServer.space_id, space_id)).order_by(McpServer.name)
        )
    ).all()
    return ResponseUtil.ok({"items": [public_view(row) for row in rows], "available": True, "reason": ""})


@router.post("/mcp-servers/import")
async def mcp_import(
    payload: McpImport, db: AsyncSession = Depends(get_session), space_id: int | None = Depends(current_space)
):
    rows = await import_servers(db, payload.config, space_id)
    return ResponseUtil.ok({"items": [public_view(row) for row in rows]})


@router.get("/mcp-servers/{server_id}/edit")
async def mcp_edit_config(server_id: int, db: AsyncSession = Depends(get_session)):
    row = await db.get(McpServer, server_id)
    if not row:
        raise HTTPException(404, "MCP 服务不存在")
    return ResponseUtil.ok(editable_view(row))


@router.put("/mcp-servers/{server_id}")
async def mcp_update(server_id: int, payload: McpUpdate, db: AsyncSession = Depends(get_session)):
    row = await db.get(McpServer, server_id)
    if not row:
        raise HTTPException(404, "MCP 服务不存在")
    return ResponseUtil.ok(await update_server(db, row, payload.config, payload.credential_action))


@router.post("/mcp-servers/{server_id}/test")
async def mcp_test(server_id: int, db: AsyncSession = Depends(get_session)):
    row = await db.get(McpServer, server_id)
    if not row:
        raise HTTPException(404, "MCP 服务不存在")
    return ResponseUtil.ok(await test_server(db, row))


@router.patch("/mcp-servers/{server_id}")
async def mcp_enable(server_id: int, payload: McpEnable, db: AsyncSession = Depends(get_session)):
    row = await db.get(McpServer, server_id)
    if not row:
        raise HTTPException(404, "MCP 服务不存在")
    if payload.enabled and row.transport == "sse":
        raise HTTPException(409, "旧版 SSE 服务仅支持连接测试，暂不能在会话中运行；请改用 Streamable HTTP")
    if payload.enabled and (row.status != "connected" or not row.tools_json):
        raise HTTPException(409, "请先成功测试连接并发现至少一个工具")
    row.enabled = payload.enabled
    await db.commit()
    await db.refresh(row)
    return ResponseUtil.ok(public_view(row))


@router.delete("/mcp-servers/{server_id}")
async def mcp_delete(server_id: int, db: AsyncSession = Depends(get_session)):
    row = await db.get(McpServer, server_id)
    if not row:
        raise HTTPException(404, "MCP 服务不存在")
    await db.delete(row)
    await db.commit()
    return ResponseUtil.ok()


@router.get("/models")
async def models(db: AsyncSession = Depends(get_session)):
    connections = await list_connections(db)
    return ResponseUtil.ok(
        {
            "items": [
                {
                    "id": str(connection["id"]),
                    "name": connection["name"],
                    "model": connection["model"],
                    "provider": "OpenAI-compatible",
                    "enabled": True,
                }
                for connection in connections
                if connection["enabled"]
            ]
        }
    )
