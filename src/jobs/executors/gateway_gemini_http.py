"""Compose AoiTalk Job tools into the generic Gemini transport."""
from home_mcp_gateway.server import mcp
from home_mcp_gateway.gemini_http import main
from .gateway_worker_http import register_job_tools


def run():
    register_job_tools(mcp)
    main(mcp=mcp)


if __name__ == "__main__":
    run()
