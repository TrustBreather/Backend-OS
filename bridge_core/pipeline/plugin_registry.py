from bridge_core.pipeline.context import PipelineContext
from bridge_core.logger import log_to_file, colorize_json_for_log

class PluginRegistry:
    @staticmethod
    def resolve_tools(ctx: PipelineContext) -> PipelineContext:
        for plugin in ctx.bridge_settings.get("plugins", []):
            if plugin.get("enabled"):
                for p_tool in plugin.get("tools", []):
                    ctx.tools.append(p_tool)
                    name = p_tool.get("function", {}).get("name")
                    if name:
                        ctx.plugin_configs[name] = {
                            "endpoint": plugin.get("execute_endpoint"),
                            "format": plugin.get("execute_format", "generic")
                        }
                if "tool" in plugin and "endpoints" in plugin:
                    p_tool = plugin["tool"]
                    if "function" not in p_tool:
                        p_tool = {"type": "function", "function": p_tool}
                    ctx.tools.append(p_tool)
                    name = p_tool.get("function", {}).get("name")
                    if name:
                        ctx.plugin_configs[name] = {
                            "is_omnibus": True,
                            "base_url": plugin.get("base_url", "").rstrip("/"),
                            "endpoints": plugin.get("endpoints", {})
                        }
                        
        if ctx.tools:
            colored_sample = colorize_json_for_log(ctx.tools[0])
        else:
            colored_sample = "{}"
        log_to_file(f"[Bridge][DEBUG] Received {len(ctx.tools)} tools. First tool sample:\n{colored_sample}")
        
        return ctx
