"""MCP server that wraps the Mythic C2 scripting API.

This exposes a curated set of Mythic operations as MCP tools by delegating to the
official ``mythic`` PyPI package (MythicMeta/Mythic_Scripting), which talks to a
Mythic instance over its GraphQL/WebSocket API. A raw ``graphql`` passthrough tool
is included so any query/mutation/subscription-backed field can be reached even if
it is not wrapped as a dedicated tool.

Verified against mythic package v0.2.x (Mythic 3.x/4.x, scripting version "4").

Authorized/training use only. Point it at a Mythic server you are allowed to operate.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

# The scripting package exposes everything through this single module.
from mythic import mythic as mythic_api
from mythic import mythic_classes

logger = logging.getLogger("mythic-mcp")

mcp = FastMCP("mythic-c2")

# --------------------------------------------------------------------------- #
# Configuration (via environment variables)
# --------------------------------------------------------------------------- #


def _env_bool(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


class Config:
    server_ip: str = os.environ.get("MYTHIC_SERVER_IP", "127.0.0.1")
    server_port: int = int(os.environ.get("MYTHIC_SERVER_PORT", "7443"))
    ssl: bool = _env_bool("MYTHIC_SSL", True)
    timeout: int = int(os.environ.get("MYTHIC_TIMEOUT", "-1"))
    # Auth: prefer an API token; fall back to username/password.
    apitoken: str | None = os.environ.get("MYTHIC_API_TOKEN") or None
    username: str | None = os.environ.get("MYTHIC_USERNAME") or None
    password: str | None = os.environ.get("MYTHIC_PASSWORD") or None
    download_dir: Path = Path(
        os.environ.get("MYTHIC_MCP_DOWNLOAD_DIR", "./mythic_downloads")
    ).expanduser()


# --------------------------------------------------------------------------- #
# Lazy, shared authenticated client
# --------------------------------------------------------------------------- #

_client: mythic_classes.Mythic | None = None
_client_lock = asyncio.Lock()


async def get_client() -> mythic_classes.Mythic:
    """Return a logged-in Mythic client, creating it on first use."""
    global _client
    if _client is not None:
        return _client
    async with _client_lock:
        if _client is not None:
            return _client
        if not Config.apitoken and not (Config.username and Config.password):
            raise RuntimeError(
                "No Mythic credentials configured. Set MYTHIC_API_TOKEN, or "
                "MYTHIC_USERNAME and MYTHIC_PASSWORD."
            )
        _client = await mythic_api.login(
            server_ip=Config.server_ip,
            server_port=Config.server_port,
            username=Config.username,
            password=Config.password,
            apitoken=Config.apitoken,
            ssl=Config.ssl,
            timeout=Config.timeout,
        )
        logger.info("Authenticated to Mythic at %s:%s", Config.server_ip, Config.server_port)
        return _client


def _safe_filename(name: str, fallback: str) -> str:
    name = os.path.basename(name or "").strip()
    name = "".join(c for c in name if c.isalnum() or c in "._- ")
    return name or fallback


async def _drain(agen) -> list[dict]:
    """Collect every item from a Mythic async-generator that yields batches."""
    out: list[dict] = []
    async for batch in agen:
        if isinstance(batch, list):
            out.extend(batch)
        else:
            out.append(batch)
    return out


# --------------------------------------------------------------------------- #
# Identity / operations
# --------------------------------------------------------------------------- #


@mcp.tool()
async def whoami() -> dict:
    """Return the authenticated operator identity and current operation context."""
    client = await get_client()
    return await mythic_api.get_me(mythic=client)


@mcp.tool()
async def list_operations() -> list[dict]:
    """List the operations visible to the authenticated operator."""
    client = await get_client()
    return await mythic_api.get_operations(mythic=client)


# --------------------------------------------------------------------------- #
# Callbacks (active agents)
# --------------------------------------------------------------------------- #


@mcp.tool()
async def list_active_callbacks(custom_return_attributes: str | None = None) -> list[dict]:
    """List currently active callbacks (live agent sessions).

    Args:
        custom_return_attributes: Optional GraphQL selection set to override the
            default returned fields. Must include ``id`` if provided.
    """
    client = await get_client()
    return await mythic_api.get_all_active_callbacks(
        mythic=client, custom_return_attributes=custom_return_attributes
    )


@mcp.tool()
async def list_all_callbacks(custom_return_attributes: str | None = None) -> list[dict]:
    """List all callbacks, including inactive/dead ones."""
    client = await get_client()
    return await mythic_api.get_all_callbacks(
        mythic=client, custom_return_attributes=custom_return_attributes
    )


# --------------------------------------------------------------------------- #
# Tasking
# --------------------------------------------------------------------------- #


@mcp.tool()
async def list_tasks(callback_display_id: int | None = None) -> list[dict]:
    """List tasks for the current operation, optionally scoped to one callback.

    Args:
        callback_display_id: The operator-facing callback id to filter by.
    """
    client = await get_client()
    return await mythic_api.get_all_tasks(
        mythic=client, callback_display_id=callback_display_id
    )


@mcp.tool()
async def issue_task(
    command_name: str,
    callback_display_id: int,
    parameters: str = "",
    parameters_json: dict | None = None,
    token_id: int | None = None,
    wait_for_complete: bool = False,
    timeout: int | None = None,
) -> dict:
    """Issue a command to a callback (agent).

    Provide parameters in exactly one of two ways:
      * ``parameters`` as a command-line string (e.g. ``"-Path C:\\\\"``) — Mythic
        records the tasking location as ``command_line``.
      * ``parameters_json`` as a structured object — recorded as ``scripting``.

    Args:
        command_name: Command to run, e.g. ``shell``, ``ls``, ``cat``.
        callback_display_id: Target callback's operator-facing id.
        parameters: Command-line argument string (used if parameters_json is None).
        parameters_json: Structured parameter object (takes precedence if set).
        token_id: Optional Mythic token id to run the task under.
        wait_for_complete: Block until the task reaches a terminal status.
        timeout: Seconds to wait when wait_for_complete is true.

    Returns:
        The created task record (includes ``display_id`` and ``status``). When
        ``wait_for_complete`` is true, returns the completed task fields.
    """
    client = await get_client()
    params: Any = parameters_json if parameters_json is not None else parameters
    return await mythic_api.issue_task(
        mythic=client,
        command_name=command_name,
        parameters=params,
        callback_display_id=callback_display_id,
        token_id=token_id,
        wait_for_complete=wait_for_complete,
        timeout=timeout,
    )


@mcp.tool()
async def issue_task_and_wait(
    command_name: str,
    callback_display_id: int,
    parameters: str = "",
    parameters_json: dict | None = None,
    token_id: int | None = None,
    timeout: int | None = None,
) -> dict:
    """Issue a command and wait for its aggregated output.

    Returns a dict with ``output`` (decoded UTF-8 text), ``bytes`` (length of the
    raw output), and ``output_base64`` (base64 of the raw bytes, for binary output).
    """
    client = await get_client()
    params: Any = parameters_json if parameters_json is not None else parameters
    raw: bytes = await mythic_api.issue_task_and_waitfor_task_output(
        mythic=client,
        command_name=command_name,
        parameters=params,
        callback_display_id=callback_display_id,
        token_id=token_id,
        timeout=timeout,
    )
    return {
        "output": raw.decode("utf-8", errors="replace"),
        "bytes": len(raw),
        "output_base64": base64.b64encode(raw).decode("ascii"),
    }


@mcp.tool()
async def get_task_output(task_display_id: int) -> dict:
    """Fetch and decode all output responses for a task.

    Args:
        task_display_id: The operator-facing task id.

    Returns:
        A dict with the decoded ``output`` text and the number of ``responses``.
    """
    client = await get_client()
    responses = await mythic_api.get_all_task_output_by_id(
        mythic=client, task_display_id=task_display_id
    )
    decoded = []
    for r in responses:
        text = r.get("response_text", "")
        try:
            decoded.append(base64.b64decode(text).decode("utf-8", errors="replace"))
        except Exception:
            decoded.append(str(text))
    return {"task_display_id": task_display_id, "responses": len(responses), "output": "".join(decoded)}


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #


@mcp.tool()
async def list_commands(
    payload_type_name: str, custom_return_attributes: str | None = None
) -> list[dict]:
    """List the commands available for a payload type.

    Args:
        payload_type_name: Agent/payload type, e.g. ``poseidon``, ``apollo``.
        custom_return_attributes: Optional GraphQL selection set to override the
            default fields. Must include ``attributes`` and ``cmd`` if provided.

    Returns:
        One record per command (name, help text, attributes, etc.). Use a command's
        name with ``issue_task``, and ``get_command_parameters`` for its arguments.
    """
    client = await get_client()
    return await mythic_api.get_all_commands_for_payloadtype(
        mythic=client,
        payload_type_name=payload_type_name,
        custom_return_attributes=custom_return_attributes,
    )


@mcp.tool()
async def get_command_parameters(command_name: str, payload_type_name: str) -> Any:
    """Get the parameter specification for a single command.

    Shows each parameter's name, CLI name, type, default, required flag, choices,
    and parameter group — what you need to populate ``issue_task``'s
    ``parameters``/``parameters_json``.

    Args:
        command_name: The command, e.g. ``ls``, ``download``.
        payload_type_name: The payload type the command belongs to.
    """
    client = await get_client()
    return await mythic_api.get_command_parameter_options(
        mythic=client, command_name=command_name, payload_type_name=payload_type_name
    )


# --------------------------------------------------------------------------- #
# Payloads
# --------------------------------------------------------------------------- #


@mcp.tool()
async def list_payloads(custom_return_attributes: str | None = None) -> list[dict]:
    """List payloads registered with Mythic."""
    client = await get_client()
    return await mythic_api.get_all_payloads(
        mythic=client, custom_return_attributes=custom_return_attributes
    )


@mcp.tool()
async def create_payload(
    payload_type_name: str,
    filename: str,
    operating_system: str,
    c2_profiles: list[dict],
    commands: list[str] | None = None,
    build_parameters: list[dict] | None = None,
    description: str = "",
    include_all_commands: bool = False,
    wait_for_build: bool = True,
    timeout: int | None = None,
) -> dict:
    """Build a new payload.

    Args:
        payload_type_name: Agent/payload type, e.g. ``poseidon``, ``apollo``.
        filename: Output filename for the payload.
        operating_system: Target OS, e.g. ``macOS``, ``Windows``, ``Linux``.
        c2_profiles: List of profile dicts, each:
            ``{"c2_profile": "http", "c2_profile_parameters": {"callback_host": "...", "callback_port": "80"}}``
        commands: Command names to include. None/empty => Mythic picks defaults.
        build_parameters: List of ``{"name": ..., "value": ...}`` build options.
        description: Free-text description shown in the UI.
        include_all_commands: Include every command valid for the OS.
        wait_for_build: Wait for the build container to finish (return_on_complete).
        timeout: Seconds to wait when wait_for_build is true.

    Returns:
        The payload record. Capture its ``uuid`` to download it with download_payload.
    """
    client = await get_client()
    return await mythic_api.create_payload(
        mythic=client,
        payload_type_name=payload_type_name,
        filename=filename,
        operating_system=operating_system,
        c2_profiles=c2_profiles,
        commands=commands,
        build_parameters=build_parameters,
        description=description,
        return_on_complete=wait_for_build,
        timeout=timeout,
        include_all_commands=include_all_commands,
    )


@mcp.tool()
async def download_payload(payload_uuid: str, save_as: str | None = None) -> dict:
    """Download a built payload's bytes to the local download directory.

    Args:
        payload_uuid: The payload UUID (from create_payload / list_payloads).
        save_as: Optional filename to save under. Defaults to the UUID.

    Returns:
        A dict with the saved ``path`` and ``bytes`` written.
    """
    client = await get_client()
    data: bytes = await mythic_api.download_payload(mythic=client, payload_uuid=payload_uuid)
    Config.download_dir.mkdir(parents=True, exist_ok=True)
    name = _safe_filename(save_as or payload_uuid, payload_uuid)
    path = Config.download_dir / name
    path.write_bytes(data)
    return {"path": str(path.resolve()), "bytes": len(data)}


# --------------------------------------------------------------------------- #
# Files downloaded from agents
# --------------------------------------------------------------------------- #


@mcp.tool()
async def list_downloaded_files(custom_return_attributes: str | None = None) -> list[dict]:
    """List files that agents have downloaded back to Mythic (metadata only).

    Use the ``agent_file_id`` from a result with ``download_file`` to get bytes.
    """
    client = await get_client()
    return await _drain(
        mythic_api.get_all_downloaded_files(
            mythic=client, custom_return_attributes=custom_return_attributes
        )
    )


@mcp.tool()
async def download_file(file_uuid: str, save_as: str | None = None) -> dict:
    """Download a file by its Mythic file UUID (agent_file_id) to local disk.

    Args:
        file_uuid: The ``agent_file_id`` of the file in Mythic.
        save_as: Optional local filename. Defaults to the UUID.

    Returns:
        A dict with the saved ``path`` and ``bytes`` written.
    """
    client = await get_client()
    data: bytes = await mythic_api.download_file(mythic=client, file_uuid=file_uuid)
    Config.download_dir.mkdir(parents=True, exist_ok=True)
    name = _safe_filename(save_as or file_uuid, file_uuid)
    path = Config.download_dir / name
    path.write_bytes(data)
    return {"path": str(path.resolve()), "bytes": len(data)}


# --------------------------------------------------------------------------- #
# Process listings
# --------------------------------------------------------------------------- #


@mcp.tool()
async def list_processes(host: str | None = None) -> list[dict]:
    """List processes Mythic knows about, optionally filtered by host substring."""
    client = await get_client()
    return await _drain(mythic_api.get_all_processes(mythic=client, host=host))


# --------------------------------------------------------------------------- #
# Raw GraphQL escape hatch
# --------------------------------------------------------------------------- #


@mcp.tool()
async def graphql(query: str, variables: dict | None = None) -> dict:
    """Run a raw GraphQL query or mutation against Mythic's Hasura endpoint.

    This reaches any field the dedicated tools do not wrap. Subscriptions are not
    supported here (they are long-lived streams); use the typed tools for those.

    Args:
        query: A GraphQL query or mutation document.
        variables: Optional variables object for the document.
    """
    client = await get_client()
    return await mythic_api.execute_custom_query(mythic=client, query=query, variables=variables)


def main() -> None:
    logging.basicConfig(level=os.environ.get("MYTHIC_MCP_LOG_LEVEL", "INFO"))
    # Default transport is stdio, which is what MCP clients (e.g. Claude Desktop) use.
    mcp.run()


if __name__ == "__main__":
    main()
