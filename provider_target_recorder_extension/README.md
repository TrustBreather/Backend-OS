# Provider Target Recorder Extension

Small Manifest V3 extension for recording the two UI targets needed by chat-provider automation:

- `textbox`: where prompts are injected.
- `submit`: where the send action is triggered.

It is intentionally separate from the Swarm extension so provider UI changes can be recorded and exported without touching runtime automation code first.

## Usage

1. Open `chrome://extensions` or `edge://extensions`.
2. Enable developer mode.
3. Load unpacked extension from this folder:
   `provider_target_recorder_extension`
4. Open a provider page such as DeepSeek, ChatGPT, Gemini, or Grok.
5. Click the extension icon.
6. Click `Record Textbox`. A small recorder panel opens on the page.
7. If the browser popup is still open, click the page once to dismiss it.
8. In the page recorder panel, click `Textbox`, then click the prompt textbox on the page.
9. Use the page recorder panel again for `Submit`, then click the send button on the page.
10. Open the extension popup and use `Test` to validate that both selectors are still found.
11. Use `Copy JSON` or `Export JSON`.

## Output

The exported profile contains selector candidates for only the two required targets:

```json
{
  "schema": "provider-target-profile@1",
  "provider": "deepseek",
  "host": "chat.deepseek.com",
  "targets": {
    "textbox": {
      "selectors": []
    },
    "submit": {
      "selectors": []
    }
  }
}
```

The recorder stores candidates, not just one brittle full DOM path. Runtime code should try selectors in order and keep fallback click or Enter behavior for submit.
