"""
File-Level Description
======================
This file, `mcp_client.py`, represents the Model Context Protocol (MCP) Client logic.
Acting as a bridging conversational tool, it parses user inputs, asks Anthropic's Claude LLM 
for evaluation, intercepts 'Tool execution' requests, seamlessly interacts with our Server, 
and reports those Server results back directly to Claude.

Architectural Diagram (Client Side):
------------------------------------
               User Input
                   |
                   v
       +-----------------------+     Tools     +------------------+
       |   MCP Client REPL     | <===========> |  MCP Server(s)   |
       |  (Python Task Loop)   |    stdio      | (e.g. arxiv API) |
       +-----------------------+               +------------------+
             ^           |     
  Send Query |           | Receive Tool Use Req
  w/ schemas |           | or Final Text Reply
             |           v
       +-----------------------+
       | Anthropic LLM API     |
       | (Claude 3.7 Sonnet)   |
       +-----------------------+

In essence:
1. The client maintains standard Input/Output pipelines to executing MCP server processes.
2. Reads the schema provided by the Server at initialization.
3. Provides that list of schemas to Anthropic.
4. Orchestrates the physical local execution when Anthropic decides a Tool needs running.
"""

from dotenv import load_dotenv          # used to grab .env file values (like the Anthropic API Key)
from anthropic import Anthropic       # official library connecting to the Claude language model
from mcp import ClientSession, StdioServerParameters  # client base logic and standard IO configurations
from mcp.client.stdio import stdio_client # the specific IO stream interface for MCP clients
from typing import List, Dict, TypedDict  # standard python types to assist with schema data typing
from contextlib import AsyncExitStack     # powerful context manager for keeping resources alive cleanly
import json              # used to parse standard config JSON files
import asyncio           # native async loop handler
import nest_asyncio      # prevents async loop crashing within Jupyter environments (or repeating loops)

# Line-Level Configuration

# Prevents event loop overlap crashing, standard when relying on asyncio in nested/notebook workflows
nest_asyncio.apply()

# Initializes .env file into standard environment variables 
load_dotenv()

class ToolDefinition(TypedDict):
    """
    Class-Level Description:
    ------------------------
    Typed dictionary establishing strict shape parameters for what an MCP server Tool Schema
    looks like locally within the memory state of the Client.
    """
    name: str            # Identifier string for the tool
    description: str     # Tool's functional description for LLM usage
    input_schema: dict   # Expected JSON schema mapping inputs against expected types


class MCP_ChatBot:
    """
    Class-Level Description:
    ------------------------
    The core Orchestrator. Manages connections, aggregates tools, constructs standard message threading,
    and runs the actual interactive chat loop logic.
    """
    
    def __init__(self):
        """
        Method-Level Description:
        -------------------------
        Initializes memory arrays and standard objects needed by the chatbot, ensuring
        empty slates for sessions, clients, and API instances.
        """
        # Maintain a dynamic list tracking all actively living ClientSession objects to various servers
        self.sessions: List[ClientSession] = []
        
        # Context management engine preventing abrupt closure of IO pipes and memory leaks
        self.exit_stack = AsyncExitStack()
        
        # Load the Anthropic engine using standard ENV parameters loaded via dotenv
        self.anthropic = Anthropic()
        
        # Global array to hold ALL schemas of ALL tools collected across ALL servers
        self.available_tools: List[ToolDefinition] = []
        
        # A dictionary map mapping a specific discovered 'tool_name' string to the physically running 'session'
        # Ensures that a call to 'search_papers' routes to the 'research_server' specifically.
        self.tool_to_session: Dict[str, ClientSession] = {}


    async def connect_to_server(self, server_name: str, server_config: dict) -> None:
        """
        Method-Level Description:
        -------------------------
        Connects deeply to a single specified MCP server based on JSON configuration.
        Utilizes `stdio` to initiate the server subprocess and grab its respective schemas.
        """
        try:
            # Expand our JSON mapping into python standard StdioServerParameters values
            server_params = StdioServerParameters(**server_config)
            
            # Spin up a subprocess running the respective server command and capture its read/write pipelines
            stdio_transport = await self.exit_stack.enter_async_context(
                stdio_client(server_params)
            ) 
            
            # De-structure the pipelines
            read, write = stdio_transport
            
            # Spin up a fully active Protocol Client Session over these pipelines
            session = await self.exit_stack.enter_async_context(
                ClientSession(read, write)
            )
            
            # Finalize Handshake Protocol and alert server to ready state
            await session.initialize()
            
            # Save our active session state string locally
            self.sessions.append(session)
            
            # Send an explicit command over the pipe: "Please list all the tools you support!"
            response = await session.list_tools()
            tools = response.tools
            
            # Confirm success back into console terminal
            print(f"\\nConnected to {server_name} with tools:", [t.name for t in tools])
            
            # Iterate through each fetched tool to aggregate into our local 'brain' mappings
            for tool in tools: 
                # Mapping: If LLM asks for THIS toolname -> Run the request on THIS session
                self.tool_to_session[tool.name] = session
                
                # Append Tool Schema back into LLM memory payload array
                self.available_tools.append({
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.inputSchema
                })
        except Exception as e:
            # Trap and print the failure natively without cascading explosions
            print(f"Failed to connect to {server_name}: {e}")

    async def connect_to_servers(self): 
        """
        Method-Level Description:
        -------------------------
        Reads the central config payload, locating all target servers, and aggregates
        connections to ALL of them simultaneously by iteratively firing connect_to_server.
        """
        try:
            # Standard read IO on central config mapper file
            with open("server_config.json", "r") as file:
                # Deserialize into python dict
                data = json.load(file)
            
            # Locate the key root dictionary containing our actual targets
            servers = data.get("mcpServers", {})
            
            # Loop each requested server (research_server, filesystem_server, etc)
            for server_name, server_config in servers.items():
                # Spin up and await independent connection and schema aggregation logic
                await self.connect_to_server(server_name, server_config)
        except Exception as e:
            # Handle config reading issues defensively
            print(f"Error loading server configuration: {e}")
            raise
    
    async def process_query(self, query):
        """
        Method-Level Description:
        -------------------------
        Core LLM routing engine.
        Accepts raw string queries, queries Anthropic with full structural tools payload,
        traverses tool execution, and handles multi-turn loop states to synthesize physical execution data.
        """
        # Set up standard message paradigm appending user request to the start of memory context
        messages = [{'role':'user', 'content':query}]
        
        # Fire our initial request to Claude 
        response = self.anthropic.messages.create(
            max_tokens = 2024,                      # Hard cap limiting potential cost runaway
            model = 'claude-3-7-sonnet-20250219',     # Targeted base model string
            tools = self.available_tools,           # Here we INJECT schemas natively into LLM brain context
            messages = messages                     # Provide standard contextual history
        )
        
        # Set a switch determining if Claude requires additional information or data back to progress
        process_query = True
        
        # Enter loop execution logic managing 'tool_use' requests vs final human readable text responses
        while process_query:
            assistant_content = []
            
            # Iterate across multiple possible simultaneous answers spanning the LLM response arrays
            for content in response.content:
                
                # Handling 'text' mode responses -> It implies finalization logic or non-tool chat output
                if content.type == 'text':
                    # Feed response back directly into frontend standard output
                    print(f"Claude: {content.text}")
                    assistant_content.append(content)
                    
                    # If this is the only logic block returned, Claude is done with its work logic. Terminate!
                    if(len(response.content) == 1):
                        process_query = False
                        
                # Handling 'tool_use' block logic -> Claude explicitely requested us to trigger local backend code
                elif content.type == 'tool_use':
                    assistant_content.append(content)
                    
                    # Update local state so Claude remembers it triggered this functionality 
                    messages.append({'role':'assistant', 'content':assistant_content})
                    
                    # Parse out execution request specifics natively structured by LLM
                    tool_id = content.id
                    tool_args = content.input
                    tool_name = content.name
                    
                    # Frontend debug indicating execution is firing
                    print(f"Calling tool {tool_name} with args {tool_args}")
                    
                    # Dynamically look up the Session object that physically executes this tool using Mapping dict
                    session = self.tool_to_session[tool_name] 
                    
                    # Send structural command OVER pipe to Server -> Server Runs Python -> Client Receives result string
                    result = await session.call_tool(tool_name, arguments=tool_args)
                    
                    # Build and structure user message telling Claude EXACTLY what the file system result looked like 
                    messages.append({"role": "user", 
                                      "content": [
                                          {
                                              "type": "tool_result",
                                              "tool_use_id": tool_id,
                                              "content": result.content
                                          }
                                      ]
                                    })
                    
                    # Re-trigger Anthropic context sending the results back and asking for a new generation answer 
                    response = self.anthropic.messages.create(
                        max_tokens = 2024,
                        model = 'claude-3-7-sonnet-20250219', 
                        tools = self.available_tools,
                        messages = messages
                    ) 
                    
                    # Standard break verifying that the final generation string contains explicit readable strings
                    if(len(response.content) == 1 and response.content[0].type == "text"):
                        print(f"Claude: {response.content[0].text}")
                        process_query = False

    async def chat_loop(self):
        """
        Method-Level Description:
        -------------------------
        Interactive terminal loop running continuously until human triggers a kill command locally.
        Runs entirely synchronously looking for inputs blocking async execution locally.
        """
        print("\\nMCP Chatbot Started!")
        print("Type your queries or 'quit' to exit.")
        
        while True:
            try:
                # Capture terminal standard input text logic locally
                query = input("\\nQuery: ").strip()
        
                # Catch exact kill phrase, breaking out of while loop immediately natively
                if query.lower() == 'quit':
                    break
                    
                # Await LLM context firing block internally based on human text payload sequence
                await self.process_query(query)
                print("\\n")
                    
            except Exception as e:
                # Provide native python traceback locally for bug isolation without blowing out terminal context
                print(f"\\nError: {str(e)}")
    
    async def cleanup(self): 
        """
        Method-Level Description:
        -------------------------
        Releases the physical IO stream holds mapping to MCP server processes.
        Critical memory cleanup pipeline preventing runaway standard IO execution processes stacking on machine.
        """
        await self.exit_stack.aclose()


async def main():
    """
    Method-Level Description:
    -------------------------
    Python execution mapping orchestrator handling boot up workflow logics.
    """
    chatbot = MCP_ChatBot()
    try:
        # Step 1: Initialize all tool and stream bindings across JSON payloads
        await chatbot.connect_to_servers() 
        # Step 2: Surrender main thread loop strictly to endless chat logic
        await chatbot.chat_loop()
    finally:
        # Step 3: Irrespective of what crashed or occurred, violently force close all background IO processes
        await chatbot.cleanup() 


if __name__ == "__main__":
    # Initiate root native library executing task logic asynchronous main hook
    asyncio.run(main())
