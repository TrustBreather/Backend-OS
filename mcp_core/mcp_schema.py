from typing import Any, Dict, List

def get_mcp_tools_list() -> List[Dict[str, Any]]:
    """
    Returns the standards-compliant discovery list of mapped BackendOS tools.
    """
    return [
        {
            "name": "run_command",
            "description": "[WARNING] MUST use non-interactive flags (e.g. -y, --force, --yes) for all commands to prevent blocking. Execute shell commands with security policy gating, automatic output capture, and full context tracking. Supports running background processes and automatically handles execution environment constraints.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "The exact shell command line string to execute.",
                    },
                    "shell": {
                        "type": "string",
                        "description": "Shell to use (powershell, cmd, bash, zsh, python). Default is powershell.",
                        "default": "powershell",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Current working directory for the command. Can be relative to workspace root.",
                    },
                    "timeout_sec": {
                        "type": "integer",
                        "description": "Execution timeout in seconds (max 300).",
                        "default": 30,
                    },
                    "requires_admin": {
                        "type": "boolean",
                        "description": "Run with administrator/elevated privileges.",
                        "default": False,
                    },
                },
                "required": ["command"],
            },
        },
        {
            "name": "fs_list",
            "description": "List contents of a directory securely within the workspace. Returns file and folder names, metadata, and handles pattern matching.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path to list."},
                    "pattern": {
                        "type": "string",
                        "description": "Glob pattern to filter files (e.g. *.py). Default is *.",
                        "default": "*",
                    },
                    "recursive": {
                        "type": "boolean",
                        "description": "List subdirectories recursively.",
                        "default": False,
                    },
                    "directories_only": {
                        "type": "boolean",
                        "description": "Only return directory entries.",
                        "default": False,
                    },
                },
                "required": ["path"],
            },
        },
        {
            "name": "fs_read",
            "description": "Read file contents securely within the workspace. Handles text decoding gracefully.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to read."},
                    "max_bytes": {
                        "type": "integer",
                        "description": "Maximum number of bytes to read.",
                        "default": 50000,
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "Start line number to read from (1-indexed)."
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "End line number to read to."
                    },
                    "include_line_numbers": {
                        "type": "boolean",
                        "description": "Prefix each line with its line number.",
                        "default": False
                    }
                },
                "required": ["path"],
            },
        },
        {
            "name": "fs_replace",
            "description": "Safely replace specific text blocks in a file. Uses fuzzy matching so exact whitespace/indentation is not strictly required. Best for code edits.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Target file path."},
                    "replacements": {
                        "type": "array",
                        "description": "List of replacements to apply.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "old_text": {"type": "string", "description": "Exact text to find and replace. Must match exactly once."},
                                "new_text": {"type": "string", "description": "Text to replace it with."}
                            },
                            "required": ["old_text", "new_text"]
                        }
                    }
                },
                "required": ["path", "replacements"],
            },
        },
        {
            "name": "fs_search",
            "description": "Search for text or regex patterns in files.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Text or regex to search for."},
                    "path": {"type": "string", "description": "File or directory to search in.", "default": "."},
                    "is_regex": {"type": "boolean", "description": "Treat query as regex.", "default": False},
                    "case_sensitive": {"type": "boolean", "description": "Case sensitive search.", "default": True},
                    "file_pattern": {"type": "string", "description": "Glob pattern to filter files.", "default": "*"}
                },
                "required": ["query"],
            },
        },
        {
            "name": "fs_write",
            "description": "[WARNING] STRICTLY FOR CREATING NEW FILES ONLY. Write new content to a file securely within the workspace. Do NOT use this tool to modify existing files (to prevent code truncation or hallucination). For modifying existing files, you MUST use `fs_replace` instead. Automatically creates parent directories if needed.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Target file path."},
                    "content": {
                        "type": "string",
                        "description": "Content string to write into the new file.",
                    },
                    "encoding": {
                        "type": "string",
                        "description": "File encoding (e.g. utf-8).",
                        "default": "utf-8",
                    },
                    "overwrite": {
                        "type": "boolean",
                        "description": "Overwrite existing file content.",
                        "default": True,
                    },
                },
                "required": ["path", "content"],
            },
        },
        {
            "name": "term_start",
            "description": "[WARNING] Discouraged for normal commands. Use `run_command` instead whenever possible. Start an interactive, persistent terminal session for commands requiring long-running interaction or REPL capabilities.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Initial command or shell to start.",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Starting directory for the terminal session. Defaults to workspace root.",
                    },
                    "shell": {
                        "type": "string",
                        "description": "Shell type (powershell, cmd, bash, zsh, python).",
                        "default": "powershell",
                    },
                    "timeout_sec": {
                        "type": "integer",
                        "description": "Session inactivity timeout in seconds.",
                        "default": 900,
                    },
                },
                "required": ["command"],
            },
        },
        {
            "name": "term_send",
            "description": "Send input strings or commands to an active interactive terminal session.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {
                        "type": "string",
                        "description": "Terminal session ID returned by term_start.",
                    },
                    "input_data": {
                        "type": "string",
                        "description": "Input text/command string to send to stdin.",
                    },
                    "append_newline": {
                        "type": "boolean",
                        "description": "Automatically append newline character to input.",
                        "default": True,
                    },
                    "expect_regex": {
                        "type": "string",
                        "description": "Optional regex to wait for before sending input.",
                    },
                    "expect_timeout_ms": {
                        "type": "integer",
                        "description": "Timeout to wait for expect_regex in ms.",
                        "default": 5000,
                    },
                    "auto_reply": {
                        "type": "string",
                        "description": "Optional auto-reply string if input_data is empty and regex matched.",
                    },
                },
                "required": ["session_id", "input_data"],
            },
        },
        {
            "name": "term_read",
            "description": "Read accumulated stdout and stderr output from an active interactive terminal session.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "Terminal session ID."},
                    "max_bytes": {
                        "type": "integer",
                        "description": "Max output bytes to retrieve.",
                        "default": 65536,
                    },
                    "wait_ms": {
                        "type": "integer",
                        "description": "Time to wait for fresh output data if buffers are empty.",
                        "default": 0,
                    },
                    "offset": {
                        "type": "integer",
                        "description": "Offset to read from (legacy).",
                    },
                    "stdout_offset": {
                        "type": "integer",
                        "description": "Offset for stdout.",
                    },
                    "stderr_offset": {
                        "type": "integer",
                        "description": "Offset for stderr.",
                    },
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "term_stop",
            "description": "Stop and cleanup an active interactive terminal session.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "Terminal session ID to stop."},
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "ui_snapshot",
            "description": "Capture a visual screenshot of the OS desktop or window, complete with automated OCR block extraction and UI accessibility tree hierarchy. Returns text observation + artifact_id by default. Set include_image=true only if you need the raw PNG bytes.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "description": "Capture mode (desktop, window, region).",
                        "default": "desktop",
                    },
                    "x": {"type": "integer", "description": "X coordinate for region mode."},
                    "y": {"type": "integer", "description": "Y coordinate for region mode."},
                    "width": {"type": "integer", "description": "Width for region mode."},
                    "height": {"type": "integer", "description": "Height for region mode."},
                    "ocr_enabled": {
                        "type": "boolean",
                        "description": "Perform OCR text block extraction.",
                        "default": True,
                    },
                    "ui_tree_enabled": {
                        "type": "boolean",
                        "description": "Extract Windows accessibility UI controls tree.",
                        "default": True,
                    },
                    "ocr_lang": {
                        "type": "string",
                        "description": "Language for OCR (e.g. 'eng+vie').",
                        "default": "eng+vie",
                    },
                    "max_ocr_blocks": {
                        "type": "integer",
                        "description": "Max OCR blocks to return.",
                        "default": 500,
                    },
                    "include_image": {
                        "type": "boolean",
                        "description": "Embed raw PNG base64 image in response. Default false — use artifact_id URL instead to avoid large payloads.",
                        "default": False,
                    },
                    "save_artifact": {
                        "type": "boolean",
                        "description": "Whether to save screenshot as artifact.",
                        "default": True,
                    },
                },
                "required": [],
            },
        },
        {
            "name": "ui_find_text",
            "description": "Find text on the screen using OCR and return its coordinates without clicking. Very useful to save LLM tokens compared to reading the full snapshot OCR blocks.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to search for."},
                    "case_sensitive": {"type": "boolean", "description": "Whether search is case sensitive.", "default": False},
                    "artifact_id": {"type": "string", "description": "Optional: artifact ID of a previous screenshot to search within (saves time)."},
                    "mode": {"type": "string", "description": "Capture mode (desktop, window, region).", "default": "desktop"},
                    "x": {"type": "integer", "description": "X coordinate for region mode."},
                    "y": {"type": "integer", "description": "Y coordinate for region mode."},
                    "width": {"type": "integer", "description": "Width for region mode."},
                    "height": {"type": "integer", "description": "Height for region mode."},
                    "ocr_lang": {"type": "string", "description": "Language for OCR (e.g. 'eng+vie').", "default": "eng+vie"},
                },
                "required": ["text"],
            },
        },
        {
            "name": "ui_click",
            "description": "Perform a mouse click at specific screen coordinates or target a specific UI control ID retrieved from ui_snapshot.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "x": {"type": "integer", "description": "X coordinate on screen."},
                    "y": {"type": "integer", "description": "Y coordinate on screen."},
                    "control_id": {
                        "type": "string",
                        "description": "Optional UI element automation/control ID to click directly.",
                    },
                    "button": {
                        "type": "string",
                        "description": "Mouse button to click (left, right, middle).",
                        "default": "left",
                    },
                    "window_title": {
                        "type": "string",
                        "description": "Optional window title to bring to focus before clicking.",
                    },
                },
                "required": [],
            },
        },
        {
            "name": "ui_type",
            "description": "Simulate keyboard typing into the currently focused active window.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "String text to type."},
                    "delay_ms": {
                        "type": "integer",
                        "description": "Delay in milliseconds between individual keystrokes.",
                        "default": 50,
                    },
                    "window_title": {
                        "type": "string",
                        "description": "Optional window title to bring to focus before typing.",
                    },
                },
                "required": ["text"],
            },
        },
        {
            "name": "ui_key",
            "description": "Send specific keyboard keys or combinations (e.g., 'enter', 'tab', 'esc', '^s' for Ctrl+S). Critical for navigating forms, opening dialogs, and saving files.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Key or key combination to send (e.g., 'enter', '^s', '{VK_ESCAPE}')."},
                    "window_title": {
                        "type": "string",
                        "description": "Optional window title to bring to focus before sending keys.",
                    },
                },
                "required": ["key"],
            },
        },
        {
            "name": "ui_wait_text",
            "description": "Block and wait for specific text to appear on screen. More efficient than repeatedly taking snapshots.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "expect_text": {"type": "string", "description": "Text to wait for (regex supported)."},
                    "timeout_ms": {
                        "type": "integer",
                        "description": "Maximum time to wait in milliseconds.",
                        "default": 10000,
                    },
                    "mode": {
                        "type": "string",
                        "description": "Capture mode (desktop, window, region).",
                        "default": "desktop",
                    },
                    "x": {"type": "integer", "description": "X coordinate for region mode."},
                    "y": {"type": "integer", "description": "Y coordinate for region mode."},
                    "width": {"type": "integer", "description": "Width for region mode."},
                    "height": {"type": "integer", "description": "Height for region mode."},
                    "window_title": {"type": "string", "description": "Optional window title to bring to focus before waiting."},
                    "ocr_lang": {"type": "string", "description": "Language for OCR (e.g. 'eng+vie').", "default": "eng+vie"},
                    "max_ocr_blocks": {"type": "integer", "description": "Max OCR blocks to return.", "default": 800},
                    "poll_interval_ms": {"type": "integer", "description": "Polling interval in milliseconds.", "default": 500},
                },
                "required": ["expect_text"],
            },
        },
        {
            "name": "ui_click_text",
            "description": "Find text on screen via OCR and click it directly in one step. Convenience tool combining ui_find_text and ui_click.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to find and click."},
                    "button": {
                        "type": "string",
                        "description": "Mouse button to click (left, right, middle).",
                        "default": "left",
                    },
                    "case_sensitive": {"type": "boolean", "description": "Case sensitive search.", "default": False},
                    "mode": {"type": "string", "description": "Capture mode (desktop, window, region).", "default": "desktop"},
                    "x": {"type": "integer", "description": "X coordinate for region mode."},
                    "y": {"type": "integer", "description": "Y coordinate for region mode."},
                    "width": {"type": "integer", "description": "Width for region mode."},
                    "height": {"type": "integer", "description": "Height for region mode."},
                    "ocr_lang": {"type": "string", "description": "Language for OCR (e.g. 'eng+vie').", "default": "eng+vie"},
                    "max_ocr_blocks": {"type": "integer", "description": "Max OCR blocks to return.", "default": 800},
                },
                "required": ["text"],
            },
        },
        {
            "name": "plan_execute",
            "description": "Execute a multi-step plan containing multiple system operations (commands, filesystem interactions) executed sequentially or in parallel.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plan": {
                        "type": "array",
                        "description": "List of plan steps to execute.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "tool": {"type": "string", "description": "Name of the tool to execute (e.g. run_command, fs_read)."},
                                "arguments": {"type": "object", "description": "Arguments for the tool."}
                            },
                            "required": ["tool"]
                        }
                    },
                },
                "required": ["plan"],
            },
        },
        # ── UI Computer Use V2 tools ──────────────────────────────────────────
        {
            "name": "ui.engine.step",
            "description": "Run one intelligent UI control step: observe/context/plan/score/act/verify/recover/trace. Best default tool for LLM computer use.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "objective": {"type": "string", "description": "Natural language UI goal."},
                    "target_text": {"type": "string", "description": "Optional target text/label."},
                    "target_role": {"type": "string", "description": "Optional target role such as button or textbox."},
                    "expected_result": {"type": "string", "description": "Optional expected result text after action."},
                    "mode": {"type": "string", "enum": ["assistive", "autonomous", "diagnostic", "safe"], "default": "autonomous"},
                    "max_steps": {"type": "integer", "default": 5},
                    "max_actions": {"type": "integer", "default": 3},
                },
                "required": ["objective"],
            },
        },
        {
            "name": "ui.engine.run",
            "description": "Run multiple UI control steps until the goal is satisfied, budget is exhausted, or confirmation is required.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "objective": {"type": "string", "description": "Natural language UI goal."},
                    "target_text": {"type": "string"},
                    "target_role": {"type": "string"},
                    "expected_result": {"type": "string"},
                    "max_steps": {"type": "integer", "default": 8},
                    "max_actions": {"type": "integer", "default": 5},
                    "mode": {"type": "string", "enum": ["assistive", "autonomous", "diagnostic", "safe"], "default": "autonomous"},
                },
                "required": ["objective"],
            },
        },
        {
            "name": "ui.engine.context",
            "description": "Return compact UI context and working memory for the current job.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string"},
                    "max_elements": {"type": "integer", "default": 30},
                },
                "required": [],
            },
        },
        {
            "name": "ui.engine.debug_trace",
            "description": "Return detailed trace for recent UI engine decisions, candidates, chosen actions, verification and recovery.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "trace_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "limit": {"type": "integer", "default": 10},
                },
                "required": [],
            },
        },
        {
            "name": "ui.engine.diagnose",
            "description": "Diagnose why UI control failed and recommend the safest next tool/action.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string"},
                    "trace_id": {"type": "string"},
                    "symptom": {"type": "string"},
                },
                "required": [],
            },
        },
        {
            "name": "ui.engine.reset_context",
            "description": "Reset UI engine context and working memory for a job.",
            "inputSchema": {
                "type": "object",
                "properties": {
                },
                "required": [],
            },
        },
        {
            "name": "ui.observe",
            "description": "Observe the current UI state. Returns a structured list of elements with ref_ids, roles, text, and bounding boxes — no screenshot image sent to LLM. Use snapshot_id + ref_id from this response for click/type operations.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "Capture mode: active_window (default), desktop, window, region.", "default": "active_window"},
                    "include_ocr": {"type": "boolean", "description": "Run OCR on screenshot.", "default": True},
                    "include_ui_tree": {"type": "boolean", "description": "Get Windows accessibility tree.", "default": True},
                    "include_geometry": {"type": "boolean", "description": "Run deterministic classical geometry parser.", "default": True},
                    "interactive_only": {"type": "boolean", "description": "Only return clickable/typeable elements.", "default": True},
                    "max_elements": {"type": "integer", "description": "Maximum elements to return.", "default": 120},
                    "focus_ref_id": {"type": "string", "description": "Optional ref_id to inspect/focus for foveated U-DOM."},
                    "detail_level": {"type": "string", "description": "overview, summary, normal, detailed, full, or debug.", "default": "normal"},
                    "token_budget": {"type": "integer", "description": "Approximate token budget for foveated culling."},
                    "ocr_lang": {"type": "string", "description": "OCR language.", "default": "eng+vie"},
                    "min_confidence": {"type": "number", "description": "Minimum element confidence [0-1].", "default": 0.15},
                    "include_browser_dom": {"type": "boolean", "description": "Include Chrome/Edge DOM extraction (P2.1).", "default": False},
                },
                "required": [],
            },
        },
        {
            "name": "ui.find_element",
            "description": "Find elements in a snapshot by text, name, or role. Returns AMBIGUOUS status with a candidates list if >1 match is found.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id to search in."},
                    "text": {"type": "string", "description": "Text to search for."},
                    "role": {"type": "string", "description": "UI element role."},
                    "name": {"type": "string", "description": "UI element name."},
                },
                "required": ["snapshot_id"]
            }
        },
        {
            "name": "ui.click_element",
            "description": "Click a UI element by snapshot_id + ref_id (from ui_observe). More reliable than clicking raw coordinates. Includes pre-action validation and post-click verification.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id from ui_observe response."},
                    "ref_id": {"type": "string", "description": "ref_id of the element to click (e.g. 'e3')."},
                    "button": {"type": "string", "description": "Mouse button: left (default), right, middle.", "default": "left"},
                    "click_type": {"type": "string", "description": "Click type: single (default) or double.", "default": "single"},
                    "dry_run": {"type": "boolean", "description": "Only move mouse, do not click.", "default": False},
                    "verify": {"type": "boolean", "description": "Verify click had an effect.", "default": True},
                    "motion_profile": {"type": "string", "description": "Pointer movement profile: instant, smooth, or careful.", "default": "smooth"},
                    "move_duration_ms": {"type": "integer", "description": "Mouse move duration before click.", "default": 120},
                    "settle_ms": {"type": "integer", "description": "Pause after moving before input.", "default": 60},
                    "rx": {"type": "number", "description": "Optional relative x inside ref_id rect [0,1]."},
                    "ry": {"type": "number", "description": "Optional relative y inside ref_id rect [0,1]."},
                    "wait_after_ms": {"type": "integer", "description": "Wait ms after click.", "default": 250},
                    "confirmation_token": {"type": "string", "description": "Required for high-risk elements."},
                },
                "required": ["snapshot_id", "ref_id"],
            },
        },
        {
            "name": "ui.drag_within",
            "description": "Drag between two relative points inside a ref_id surface/element. Does not expose raw screen coordinates to the caller.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id from ui.observe."},
                    "ref_id": {"type": "string", "description": "Target surface/element ref_id."},
                    "from_rx": {"type": "number", "description": "Start relative x [0,1]."},
                    "from_ry": {"type": "number", "description": "Start relative y [0,1]."},
                    "to_rx": {"type": "number", "description": "End relative x [0,1]."},
                    "to_ry": {"type": "number", "description": "End relative y [0,1]."},
                    "duration_ms": {"type": "integer", "description": "Drag duration.", "default": 250},
                    "motion_profile": {"type": "string", "description": "Pointer movement profile: instant, smooth, or careful.", "default": "smooth"},
                    "move_duration_ms": {"type": "integer", "description": "Mouse move duration before drag.", "default": 140},
                    "settle_ms": {"type": "integer", "description": "Pause after moving before drag.", "default": 60},
                    "dry_run": {"type": "boolean", "description": "Resolve and move only.", "default": False},
                    "confirmation_token": {"type": "string", "description": "Required for high-risk elements."},
                },
                "required": ["snapshot_id", "ref_id", "from_rx", "from_ry", "to_rx", "to_ry"],
            },
        },
        {
            "name": "ui.draw_line",
            "description": "Draw a line between two relative points inside a ref_id surface/canvas.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id from ui.observe."},
                    "ref_id": {"type": "string", "description": "Target surface/canvas ref_id."},
                    "from_rx": {"type": "number", "description": "Start relative x [0,1]."},
                    "from_ry": {"type": "number", "description": "Start relative y [0,1]."},
                    "to_rx": {"type": "number", "description": "End relative x [0,1]."},
                    "to_ry": {"type": "number", "description": "End relative y [0,1]."},
                    "duration_ms": {"type": "integer", "description": "Draw duration.", "default": 250},
                    "motion_profile": {"type": "string", "description": "Pointer movement profile: instant, smooth, or careful.", "default": "smooth"},
                    "move_duration_ms": {"type": "integer", "description": "Mouse move duration before draw.", "default": 140},
                    "settle_ms": {"type": "integer", "description": "Pause after moving before draw.", "default": 60},
                    "dry_run": {"type": "boolean", "description": "Resolve and move only.", "default": False},
                    "confirmation_token": {"type": "string", "description": "Required for high-risk elements."},
                },
                "required": ["snapshot_id", "ref_id", "from_rx", "from_ry", "to_rx", "to_ry"],
            },
        },
        {
            "name": "ui.action_chain",
            "description": "Execute a preflighted atomic chain of ref_id-relative pointer/key steps. Blocks high-risk chains without confirmation.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id from ui.observe."},
                    "steps": {
                        "type": "array",
                        "description": "Action steps.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "op": {"type": "string", "enum": ["move_to", "mouse_down", "mouse_up", "click", "double_click", "right_click", "wait", "key", "hotkey"], "description": "Operation type."},
                                "ref_id": {"type": "string", "description": "Target element ref_id."},
                                "rx": {"type": "number", "description": "Relative X coordinate (0.0 to 1.0)."},
                                "ry": {"type": "number", "description": "Relative Y coordinate (0.0 to 1.0)."},
                                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                                "duration_ms": {"type": "integer"},
                                "move_duration_ms": {"type": "integer"},
                                "settle_ms": {"type": "integer"},
                                "wait_ms": {"type": "integer"},
                                "key": {"type": "string", "description": "Key to press."},
                                "keys": {"type": "array", "items": {"type": "string"}, "description": "Sequence of keys."}
                            },
                            "required": ["op"]
                        }
                    },
                    "dry_run": {"type": "boolean", "description": "Resolve chain without executing.", "default": False},
                    "verify": {"type": "boolean", "description": "Create post-chain verification snapshot.", "default": True},
                    "timeout_ms": {"type": "integer", "description": "Overall chain timeout.", "default": 30000},
                    "motion_profile": {"type": "string", "description": "Default pointer movement profile: instant, smooth, or careful.", "default": "smooth"},
                    "default_move_duration_ms": {"type": "integer", "description": "Default move duration for pointer steps.", "default": 140},
                    "settle_ms": {"type": "integer", "description": "Default pause after pointer moves before input.", "default": 60},
                    "confirmation_token": {"type": "string", "description": "Required for high-risk chains."},
                },
                "required": ["snapshot_id", "steps"],
            },
        },
        {
            "name": "ui.type_text",
            "description": "Type text into the focused or specified element. Uses clipboard paste by default for reliable Unicode/Vietnamese support. Optionally target a textbox by snapshot_id + ref_id.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Text to type."},
                    "snapshot_id": {"type": "string", "description": "snapshot_id from ui_observe (to target specific textbox)."},
                    "ref_id": {"type": "string", "description": "ref_id of textbox element."},
                    "strategy": {"type": "string", "description": "clipboard_paste (default) or keystroke_simulation.", "default": "clipboard_paste"},
                    "clear_before_type": {"type": "boolean", "description": "Clear field before typing.", "default": False},
                    "press_enter_after": {"type": "boolean", "description": "Press Enter after typing.", "default": False},
                    "is_sensitive": {"type": "boolean", "description": "Treat as sensitive (clears clipboard, redacts logs).", "default": False},
                },
                "required": ["text"],
            },
        },
        {
            "name": "ui.wait_condition",
            "description": "Wait for a UI condition before proceeding. More efficient than polling manually. Conditions: text_appears, text_disappears, element_appears, window_active, ui_stable, screen_changed, focus_changed.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "condition": {"type": "string", "description": "Condition to wait for: text_appears, text_disappears, element_appears, element_disappears, window_active, window_closed, ui_stable, screen_changed, focus_changed."},
                    "text": {"type": "string", "description": "Text to search for (required for text_* and element_* conditions)."},
                    "window_title": {"type": "string", "description": "Window title (for window_* conditions)."},
                    "timeout_ms": {"type": "integer", "description": "Max wait time in milliseconds.", "default": 10000},
                    "poll_interval_ms": {"type": "integer", "description": "Poll interval in ms.", "default": 500},
                    "mode": {"type": "string", "description": "Capture mode.", "default": "active_window"},
                },
                "required": ["condition"],
            },
        },
        {
            "name": "ui.verify",
            "description": "Verify a UI condition after an action. Modes: text_present, text_absent, element_present, element_absent, screen_changed, window_active.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "Verify mode: text_present, text_absent, element_present, element_absent, screen_changed, window_active."},
                    "text": {"type": "string", "description": "Text to look for."},
                    "window_title": {"type": "string", "description": "Window title for window_active mode."},
                    "snapshot_id_before": {"type": "string", "description": "Snapshot before action (for screen_changed)."},
                    "create_new_snapshot": {"type": "boolean", "description": "Create fresh snapshot for comparison.", "default": True},
                },
                "required": ["mode"],
            },
        },
        {
            "name": "ui.scroll",
            "description": "Scroll mouse wheel at a target element (by ref_id) or screen coordinates.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "direction": {"type": "string", "description": "Scroll direction: up, down (default), left, right.", "default": "down"},
                    "amount": {"type": "integer", "description": "Number of scroll clicks.", "default": 5},
                    "snapshot_id": {"type": "string", "description": "snapshot_id for ref_id resolution."},
                    "ref_id": {"type": "string", "description": "ref_id of element to scroll at."},
                    "x": {"type": "integer", "description": "X coordinate fallback."},
                    "y": {"type": "integer", "description": "Y coordinate fallback."},
                    "motion_profile": {"type": "string", "description": "Pointer movement profile: instant, smooth, or careful.", "default": "smooth"},
                    "move_duration_ms": {"type": "integer", "description": "Mouse move duration before scrolling.", "default": 100},
                    "settle_ms": {"type": "integer", "description": "Pause after moving before wheel input.", "default": 40},
                },
                "required": [],
            },
        },
        {
            "name": "ui.focus_window",
            "description": "Bring a window to the foreground by title, process name, or hwnd handle. Call before ui_observe if the target window is not active.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "window_title": {"type": "string", "description": "Partial or full window title to match."},
                    "process_name": {"type": "string", "description": "Process name (e.g. notepad.exe)."},
                    "hwnd": {"type": "string", "description": "Window handle as hex string."},
                },
                "required": [],
            },
        },
        {
            "name": "ui.list_windows",
            "description": "List all open top-level windows on the desktop with their titles, process names, and window handles.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_hidden": {"type": "boolean", "description": "Include hidden windows.", "default": False},
                    "include_minimized": {"type": "boolean", "description": "Include minimized windows.", "default": True},
                },
                "required": [],
            },
        },
        {
            "name": "ui.policy.check",
            "description": "Generate a confirmation token for a high-risk UI element action.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "snapshot_id"},
                    "ref_id": {"type": "string", "description": "ref_id of the element"},
                    "action": {"type": "string", "description": "Action (click, type, etc.)"},
                },
                "required": ["snapshot_id", "ref_id", "action"]
            }
        },
        {
            "name": "ui.policy.confirm",
            "description": "Confirm and consume a policy token.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "token": {"type": "string", "description": "Token generated by ui.policy.check"},
                    "snapshot_id": {"type": "string", "description": "snapshot_id"},
                    "ref_id": {"type": "string", "description": "ref_id of the element"},
                    "action": {"type": "string", "description": "Action (click, type, etc.)"},
                },
                "required": ["token", "snapshot_id", "ref_id", "action"]
            }
        },
        {
            "name": "ui.seek",
            "description": "Autonomously navigate through safe UI menus/dropdowns to find target text.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target_text": {"type": "string", "description": "Text to search for."},
                    "max_actions": {"type": "integer", "description": "Max actions to take.", "default": 5},
                    "mode": {"type": "string", "description": "Search mode (entropy/greedy).", "default": "entropy"},
                    "temperature": {"type": "number", "description": "Temperature for exploration.", "default": 1.0},
                },
                "required": ["target_text"]
            }
        },
        {
            "name": "ui.heal",
            "description": "Detect and close unexpected popups, ads, or error dialogs when safe.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "description": "Current snapshot ID."},
                    "auto_close": {"type": "boolean", "description": "Whether to auto close the popup.", "default": True},
                    "max_attempts": {"type": "integer", "description": "Max attempts.", "default": 3},
                },
                "required": ["snapshot_id"]
            }
        }
    ]

def get_hub_mcp_tools_list() -> List[Dict[str, Any]]:
    """Return the exact two-tool MCP control surface for ChatGPT Hub."""
    return [
        {
            "name": "launch_as_worker",
            "description": (
                "Delegates a sub-task to an independent browser worker (Gemini or DeepSeek). "
                "The worker executes the task with request-scoped client tools, and returns its result."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": "Complete description of the task for the delegated worker.",
                    },
                    "provider": {
                        "type": "string",
                        "enum": ["gemini", "deepseek"],
                        "description": "Worker provider to execute the task (gemini or deepseek). Default is gemini.",
                        "default": "gemini",
                    },
                    "tab_id": {
                        "type": ["integer", "null"],
                        "description": "Optional tab ID of an existing worker tab to reuse.",
                    },
                    "close_after_harvest": {
                        "type": "boolean",
                        "description": "Whether to close the worker after task completion.",
                        "default": False,
                    },
                    "root_session_id": {
                        "type": ["string", "null"],
                        "description": "Optional root interaction session ID to associate the lease with.",
                    },
                },
                "required": ["task"],
            },
        },
        {
            "name": "close_worker",
            "description": "Closes an active worker lease and tears down its provider surface.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "lease_id": {
                        "type": "string",
                        "description": "The worker lease ID to close.",
                    },
                    "worker_session_id": {
                        "type": "string",
                        "description": "Alias for lease_id (backwards compatibility).",
                    },
                    "tab_id": {
                        "type": ["integer", "null"],
                        "description": "Optional browser tab ID of the worker to close.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Reason for closing the worker lease.",
                        "default": "closed_by_hub",
                    },
                },
            },
        },
    ]


def get_client_harness_mcp_tools_list() -> List[Dict[str, Any]]:
    """Return the stable MCP broker surface used by ChatGPT client-harness turns.

    ChatGPT custom MCP actions are reviewed/discovered independently from an
    individual OpenAI chat-completions request.  The connector therefore needs
    a stable action contract while the exact client-owned function schemas stay
    request-scoped inside BackendOS.
    """
    return [
        {
            "name": "get_tools",
            "description": (
                "List the capabilities available to the active client-harness request. "
                "Call this before choosing a tool. The result includes an opaque request "
                "context plus opaque tool IDs, owner metadata, and JSON input schemas. "
                "Client-owned functions remain request-scoped; when MCP-Scanner integration "
                "is enabled, BackendOS also includes its stable Scanner meta-capabilities "
                "within an active request. Without an active client request, this returns "
                "status=no_active_client_request and an empty tools list; no action context "
                "is available until a new client request is active."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "action",
            "description": (
                "Request execution of one tool returned by get_tools. Pass back the exact "
                "opaque context and tool_id from that get_tools result. Dispatch is selected "
                "from the opaque tool ID/owner mapping, never from the display name. For a "
                "client-owned function BackendOS validates the request-scoped schema and "
                "relays the call to the original OpenAI client as a normal tool_call; it never "
                "executes that client-owned function internally. Scanner-owned meta-capabilities "
                "are instead executed by the BackendOS MCP-Scanner adapter and return their "
                "actual Scanner result directly. For a client-owned tool, a result with "
                "status=client_execution_requested is "
                "only a dispatch acknowledgement, not an execution result or evidence that "
                "the client operation succeeded. After that acknowledgement, do not claim "
                "success or task completion, do not issue a dependent client action, and do "
                "not produce a final answer based on the pending operation; end the current "
                "provider turn and allow BackendOS/the harness to correlate the actual client "
                "tool result. When the correlated result is supplied, consume it and continue "
                "the same logical user task automatically without asking the user to repeat or "
                "continue. Ordinary user messages are not tool results merely because their "
                "text resembles one. Use one logical client action at a time unless the selected "
                "client tool's own schema defines batching within a single invocation."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "context": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Opaque request context returned by get_tools.",
                    },
                    "tool_id": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Opaque tool ID returned by get_tools for the selected tool.",
                    },
                    "input": {
                        "type": "object",
                        "description": "Arguments for the selected client function.",
                        "additionalProperties": True,
                    },
                },
                "required": ["context", "tool_id", "input"],
                "additionalProperties": False,
            },
        },
    ]
