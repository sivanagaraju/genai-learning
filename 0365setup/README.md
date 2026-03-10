# M365 Copilot API Client
> Zero Azure setup. Just your M365 login.

## Quick Start

```bash
pip install -r requirements.txt
python copilot_client.py
```

**First run:** Set `headless=False` → log in manually once → session is saved forever.

**After that:** Set `headless=True` → Chrome runs silently in background.

---

## Features

| Feature | How |
|---|---|
| 💬 Chat | Graph API (`/beta/copilot/conversations`) |
| 🌐 Web Search | `contextualResources.webContext.isWebEnabled` |
| 📄 Inline large text | `additionalContext` (up to ~128K tokens) |
| 📎 SharePoint file | `contextualResources.sharePointResources` |
| 📁 Local file | Selenium UI automation |
| 🔄 Auto token refresh | Background thread every 50 mins |
| 🔁 Multi-turn chat | Reuse same `conv_id` |

---

## Text vs File Upload — When to Use What?

| Situation | Approach |
|---|---|
| Plain text, logs, code, articles | ✅ Inline via `context=` param (up to ~400K chars) |
| Very large text (>400K chars) | ✅ Auto-chunked across multiple turns |
| PDF, DOCX, XLSX already in SharePoint | ✅ `sharepoint_file_url=` param |
| Local PDF/DOCX on your machine | ✅ `upload_local_file_and_ask()` via Selenium |

---

## API Quick Reference

```python
copilot = CopilotClient(headless=True)

# Simple ask
result = copilot.ask("Your question here")
print(result["reply"])

# With web search off + inline context
result = copilot.ask(
    "Summarize this",
    web_search=False,
    context="...paste your document text here..."
)

# Multi-turn (keeps context)
conv_id = copilot.new_conversation()
copilot.ask("First question", conv_id=conv_id)
copilot.ask("Follow-up question", conv_id=conv_id)  # Remembers first answer

# SharePoint file
copilot.ask("Summarize this doc", sharepoint_file_url="https://...")

# Local file via Selenium
copilot.upload_local_file_and_ask("./myfile.pdf", "What does this say?")
```

---

## Token Limits

- **Inline text:** ~128K tokens = ~400,000 characters = ~300 pages
- **Chunking:** Texts larger than 400K chars are auto-split across turns
- **File upload:** Up to 512 MB via SharePoint; local files via Selenium
