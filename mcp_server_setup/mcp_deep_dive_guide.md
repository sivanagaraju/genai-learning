# Deep Dive: Building and Testing an MCP Server & Client Architecture

The Model Context Protocol (MCP) standardizes how AI applications (clients, like LLM chatbots) securely integrate with external tools, APIs, and data sources (servers). As a deep practitioner, mastering MCP shifts your dependency management from hardcoded tool executions within conversational loops to a decoupled, scalable architecture.

In this guide, we will build a complete MCP ecosystem featuring:

1. A **Python-based MCP Server** that leverages the `arxiv` package to search for and retrieve research papers.
2. An **MCP Client** (acting as an LLM Chatbot) that orchestrates interactions between Anthropic's Claude and the newly built server.
3. A robust **testing methodology** using the official MCP Inspector (`npx`).

---

## 1. Environment Setup

For optimal dependency management, we will use `uv`, a blazingly fast Python package installer and resolver. You also need Node.js installed to run the inspector.

### Initializing the Project

Open your terminal and create your project structure:

```bash
mkdir mcp_project && cd mcp_project

# Initialize a new uv environment
uv init
uv venv

# Activate the virtual environment
# On macOS/Linux:
source .venv/bin/activate
# On Windows:
.venv\Scripts\activate

# Install the necessary dependencies for both the server and client
uv add mcp arxiv anthropic python-dotenv nest_asyncio
```

---

## 2. Server Implementation: `research_server.py`

When building an MCP Server, we have two approaches: a low-level implementation managing exact Protocol limits and requests (`ListToolsRequest`, `CallToolRequest`), or a high-level approach using `FastMCP`.

We'll use **FastMCP** here. It deeply simplifies the developer experience by generating schemas automatically from Python type hints and docstrings.

Create a file named `research_server.py` and add the following code:

```python
import arxiv
import json
import os
from typing import List
from mcp.server.fastmcp import FastMCP

PAPER_DIR = "papers"

# Initialize FastMCP server with the name 'research'
mcp = FastMCP("research")

@mcp.tool()
def search_papers(topic: str, max_results: int = 5) -> List[str]:
    """
    Search for papers on arXiv based on a topic and store their information locally.
    
    Args:
        topic: The topic to search for (e.g., "quantum computing").
        max_results: Maximum number of results to retrieve (default: 5).
        
    Returns:
        List of paper IDs found in the search.
    """
    # Initialize the arXiv client
    client = arxiv.Client()

    # Search for the most relevant articles matching the queried topic
    search = arxiv.Search(
        query=topic,
        max_results=max_results,
        sort_by=arxiv.SortCriterion.Relevance
    )
    
    # Execute the search
    papers = client.results(search)
    
    # Create an isolated directory for this topic to persist findings
    path = os.path.join(PAPER_DIR, topic.lower().replace(" ", "_"))
    os.makedirs(path, exist_ok=True)
    
    file_path = os.path.join(path, "papers_info.json")

    # Try to load existing papers info to append or update
    try:
        with open(file_path, "r") as json_file:
            papers_info = json.load(json_file)
    except (FileNotFoundError, json.JSONDecodeError):
        papers_info = {}

    # Process each paper and add metadata to our local cache  
    paper_ids = []
    for paper in papers:
        short_id = paper.get_short_id()
        paper_ids.append(short_id)
        
        # Structure the paper data schema
        paper_info = {
            'title': paper.title,
            'authors': [author.name for author in paper.authors],
            'summary': paper.summary,
            'pdf_url': paper.pdf_url,
            'published': str(paper.published.date())
        }
        papers_info[short_id] = paper_info
    
    # Save updated papers_info to the json file
    with open(file_path, "w") as json_file:
        json.dump(papers_info, json_file, indent=2)
    
    print(f"Results are saved in: {file_path}")
    return paper_ids

@mcp.tool()
def extract_info(paper_id: str) -> str:
    """
    Search for information about a specific paper across all previously queried topic directories.
    
    Args:
        paper_id: The ID of the paper to look for.
        
    Returns:
        JSON string with paper information if found, error message if not found.
    """
    if not os.path.exists(PAPER_DIR):
        return f"No papers have been downloaded yet."

    for item in os.listdir(PAPER_DIR):
        item_path = os.path.join(PAPER_DIR, item)
        if os.path.isdir(item_path):
            file_path = os.path.join(item_path, "papers_info.json")
            if os.path.isfile(file_path):
                try:
                    with open(file_path, "r") as json_file:
                        papers_info = json.load(json_file)
                        if paper_id in papers_info:
                            return json.dumps(papers_info[paper_id], indent=2)
                except (FileNotFoundError, json.JSONDecodeError) as e:
                    print(f"Error reading {file_path}: {str(e)}")
                    continue
    
    return f"There's no saved information related to paper {paper_id}."

if __name__ == "__main__":
    # Initialize and run the server using the standard I/O transport layer
    mcp.run(transport='stdio')
```

### Practitioner's Note on the Server

- **Decorators mapping to Schema**: `@mcp.tool()` automatically binds your typing (`topic: str`, `max_results: int`) into a structured schema sent over the protocol. Docstrings are actively parsed into tool descriptions to guide the LLM's understanding of when to use the tool.
- **Transport Mechanism**: We are using `stdio`, making the server interact efficiently with standard inputs and outputs, bypassing direct network layers. This makes local, integrated development incredibly secure and fluid.

---

## 3. Validating the Server using the MCP Inspector

Before hooking this server up to an LLM, we must verify that its Protocol mapping is correct. The **MCP Inspector** is an interactive debugging tool.

Run the following command from the same directory where your script lives:

```bash
npx @modelcontextprotocol/inspector python research_server.py
```

*Note: If `npx` prompts you to install the package, type `y` to proceed.*

### Deep Dive: What is the Inspector actually doing?

The Inspector acts as a mock client. Here is your evaluation workflow:

1. **Connect**: The inspector spins up, allocating an ephemeral proxy address. Visit the local URL provided in the terminal (usually `http://localhost:5173`).
2. **List Tools**: Navigate through the Inspector UI to check if both `search_papers` and `extract_info` were successfully published in the schema.
3. **Execute Tool**: Manually invoke `search_papers` with arguments like `{"topic": "Transformers AI", "max_results": 2}` directly through the UI logic flow. You should see a successful JSON payload reply containing `paper_ids` and observe the actual generation of the `papers/` directory folder in your workspace!

---

## 4. Client Implementation: `mcp_client.py`

Now that our server passes inspection, let's construct the Client. The Client does the heavy lifting of acting as a conversational loop to Anthropic's Claude, capturing standard responses, handling `tool_use` events, bridging those to the MCP server, and returning `tool_result` data.

Create a file named `mcp_client.py`:

```python
import os
import json
import asyncio
import nest_asyncio
from typing import List, Dict, TypedDict
from dotenv import load_dotenv

from anthropic import Anthropic
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from contextlib import AsyncExitStack

# Apply nested asyncio for seamless terminal/Jupyter execution
nest_asyncio.apply()
load_dotenv()

class ToolDefinition(TypedDict):
    name: str
    description: str
    input_schema: dict

class MCP_ChatBot:
    def __init__(self):
        # AsyncExitStack dynamically manages resources (like standard IO streams and sessions)
        self.exit_stack = AsyncExitStack()
        self.sessions: List[ClientSession] = []
        self.anthropic = Anthropic() # Relies on ANTHROPIC_API_KEY from .env
        
        self.available_tools: List[ToolDefinition] = []
        self.tool_to_session: Dict[str, ClientSession] = {}

    async def connect_to_server(self, server_config: dict, server_name: str = "research_server"):
        """Connects the client to an MCP server as a subprocess and retrieves tool schemas."""
        try:
            # 1. Prepare standard I/O execution parameters
            server_params = StdioServerParameters(**server_config)
            
            # 2. Establish the transport layer via exit stack for graceful cleanup
            stdio_transport = await self.exit_stack.enter_async_context(stdio_client(server_params))
            read, write = stdio_transport
            
            # 3. Establish the client session over the transport
            session = await self.exit_stack.enter_async_context(ClientSession(read, write))
            
            # 4. Handshake: Initialize connection
            await session.initialize()
            self.sessions.append(session)
            
            # 5. Tool Discovery Phase
            response = await session.list_tools()
            tools = response.tools
            print(f"\\n[+] Connected to {server_name}. Registered Tools: {[t.name for t in tools]}\\n")
            
            # 6. Push tools to client state, ensuring the LLM is aware of them
            for tool in tools:
                self.tool_to_session[tool.name] = session
                self.available_tools.append({
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.inputSchema
                })
        except Exception as e:
            print(f"[-] Failed to connect to server: {e}")

    async def process_query(self, query: str):
        """Standard interaction loop resolving tool calls between Anthropic and the local MCP server."""
        messages = [{'role': 'user', 'content': query}]
        
        # Initial request offering our aggregated tools to Claude
        response = self.anthropic.messages.create(
            max_tokens=2048,
            model='claude-3-7-sonnet-20250219',
            tools=self.available_tools,
            messages=messages
        )
        
        processing = True
        while processing:
            assistant_content = []
            
            for content in response.content:
                if content.type == 'text':
                    # Assistant is speaking naturally to the user
                    print(f"Claude: {content.text}")
                    assistant_content.append(content)
                    
                    if len(response.content) == 1:
                        processing = False
                        
                elif content.type == 'tool_use':
                    # Assistant determined it needs a tool
                    assistant_content.append(content)
                    messages.append({'role': 'assistant', 'content': assistant_content})
                    
                    tool_id = content.id
                    tool_args = content.input
                    tool_name = content.name
                    
                    print(f"[*] Executing via MCP Server: '{tool_name}' with args {tool_args}")
                    
                    # Route execution directly through the dedicated MCP Session
                    session = self.tool_to_session[tool_name]
                    result = await session.call_tool(tool_name, arguments=tool_args)
                    
                    # Feed the underlying server response back to the LLM
                    messages.append({
                        "role": "user", 
                        "content": [{
                            "type": "tool_result",
                            "tool_use_id": tool_id,
                            "content": result.content
                        }]
                    })
                    
                    # Get the final analysis from the LLM based on tool output
                    response = self.anthropic.messages.create(
                        max_tokens=2048,
                        model='claude-3-7-sonnet-20250219',
                        tools=self.available_tools,
                        messages=messages
                    )
                    
                    if len(response.content) == 1 and response.content[0].type == "text":
                        print(f"\\nClaude: {response.content[0].text}\\n")
                        processing = False

    async def chat_loop(self):
        """Interactive REPL Chat Loop."""
        print("====== MCP Chatbot (arxiv integration) Initiated ======")
        print("Type your query or 'quit' to exit.")
        while True:
            try:
                query = input("\\nYou: ").strip()
                if query.lower() == 'quit':
                    break
                await self.process_query(query)
            except Exception as e:
                print(f"\\nError during chat loop: {str(e)}")

    async def cleanup(self):
        """Ensures subprocesses and streams are dismantled cleanly."""
        await self.exit_stack.aclose()

async def main():
    chatbot = MCP_ChatBot()
    config = {
        "command": "python",
        "args": ["research_server.py"],
        "env": None
    }
    try:
        await chatbot.connect_to_server(config)
        await chatbot.chat_loop()
    finally:
        await chatbot.cleanup()

if __name__ == "__main__":
    asyncio.run(main())
```

### Practitioner's Note on the Client

- **`tool_to_session`**: In standard monolithic chatbots, functions are physically imported. With an MCP proxy design, the code scales infinitely. A single chatbot can connect to 5 or 10 separate server endpoints, and `tool_to_session` securely delegates LLM requests to the physical pipe mapping to that specific server.
- **Graceful tear-downs with `AsyncExitStack`**: Standard `with` locks your loop execution flow. In a sophisticated agent client, the connection must remain alive while the REPL iterates in a while loop. Therefore, context managers must be bundled and dismantled in the `finally` block precisely.

## 5. Summary Check

Ensure your `.env` contains:

```env
ANTHROPIC_API_KEY=sk-ant-xxxxxxxxxxxxxx
```

To run your comprehensive environment end-to-end:

```bash
python mcp_client.py
```

Then prompt the agent directly from the terminal (e.g., *“Find 3 recent papers on AI alignment and extract the summary of the first one.”*). The client will dynamically pass the tool signature to Claude, who requests execution parameters. The client then forces the MCP server execution, bridging the result natively!
