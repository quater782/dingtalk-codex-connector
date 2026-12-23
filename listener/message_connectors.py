"""Processor factory. Codex keeps its existing implementation; CLI uses MCP tools."""
from codex_server import CodexServer
from connector_settings import selected, profile

def create(cfg, folder, handler):
    provider=selected(cfg)
    if provider=='codex': return CodexServer(folder,handler,cfg)
    from cli_message_processor import CliMessageProcessor
    return CliMessageProcessor(folder,handler,provider,profile(cfg,provider))
