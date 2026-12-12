"""Opt-in read-only reports for profiles shared with the household."""
import json
import os
from typing import Literal
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from mcp.server.mcpserver import MCPServer

server = MCPServer("study_coach", instructions="Read explicitly shared English study summaries only.")


@server.tool()
def english_study_report(person: str, period: Literal["today", "week"] = "today") -> dict:
    """查询家庭成员今天或近七天的英语练习小结。person 必须是用户指定的名字。"""
    token = os.getenv("STUDY_REPORT_TOKEN")
    if not token:
        return {"error": "未启用共享学习报告"}
    query = urlencode({"person": person, "period": period})
    req = Request("http://voice-gateway:8003/study/report?" + query,
                  headers={"Authorization": "Bearer " + token})
    try:
        with urlopen(req, timeout=3) as response:
            return json.load(response)
    except (OSError, ValueError):
        return {"error": "未共享此档案或学习服务不可用"}


if __name__ == "__main__":
    server.run("stdio")
