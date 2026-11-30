# Mythic-MCP
Mythic MCP server that exposes Mythic operations as MCP tools and talks to a Mythic instance over its GraphQL/WebSocket API. Wraps the ``mythic`` PyPI package.

# Prerequisites
In the same directory as your Mythic_MCP.py
```
python3 -m venv .
source ./bin/activate

pip install fastmcp
pip install mythic

```
# Example of Adding to Codex
'''
codex mcp add mythic-c2 --env MYTHIC_SERVER_IP=127.0.0.1 --env MYTHIC_SERVER_PORT=7443 --env MYTHIC_SSL=true --env MYTHIC_USERNAME=mythic_admin --env MYTHIC_PASSWORD=gobblegook -- /home/kali/Mythic/bin/python3 ~/Mythic/Mythic_MCP.py
'''
