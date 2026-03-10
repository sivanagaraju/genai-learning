"""
File-Level Description
======================
This file, `research_server.py`, acts as the Model Context Protocol (MCP) Server.
It leverages the `FastMCP` framework to expose two specific Python functions as "tools" to connecting MCP Clients (like an LLM Chatbot).

Architectural Diagram (Server Side):
------------------------------------
  +----------------------+          +-------------------------+
  |      MCP Client      |          |       MCP Server        |
  | (e.g. LLM Chatbot)   |  stdio   | (FastMCP: 'research')   |
  |                      | <======> |                         |
  | Send: CallToolReq    | transport| Handle Request          |
  | Recv: ToolResult     |          | Provide:                |
  +----------------------+          |  - search_papers()      |
                                    |  - extract_info()       |
                                    +-------------------------+
                                                |
                                                v
                                         +-------------+
                                         | arXiv API   |
                                         | Local Files |
                                         +-------------+

In essence:
1. The server binds `search_papers` and `extract_info` decorated with `@mcp.tool()`.
2. Upon connection to `stdio`, standard Input/Output acts as the medium of JSON RPC messaging.
3. The server natively parses arguments, executes the physical function, and replies with JSON results.

"""

import arxiv         # used to fetch research papers from the arXiv repository
import json          # used to serialize and deserialize data locally to disk
import os            # used to handle file system paths and directory creation
from typing import List        # provides type hints which FastMCP translates into schema parameters
from mcp.server.fastmcp import FastMCP  # the core class used to build our high-level MCP Server

# Line-Level Configuration
PAPER_DIR = "papers"  # Constant determining where the papers should be saved locally

# Initialize the FastMCP server with a unique identifier ('research')
mcp = FastMCP("research")

@mcp.tool()
def search_papers(topic: str, max_results: int = 5) -> List[str]:
    """
    Method-Level Description:
    -------------------------
    This tool queries the arXiv database for a given topic and extracts a specific number of results.
    It writes the metadata of the retrieved papers to a local JSON file in a created directory.
    
    Args:
        topic (str): The subject phrase to search on arXiv.
        max_results (int): The maximum count of papers to retrieve. Default is 5.
        
    Returns:
        List[str]: A list containing the string IDs of the papers that were successfully retrieved and saved.
    """
    
    # Instantiate the arXiv client
    client = arxiv.Client()

    # Create a search query targeting 'topic', capping at 'max_results', and sorting by relevance
    search = arxiv.Search(
        query=topic,            # the search string
        max_results=max_results,  # limit on number of return objects
        sort_by=arxiv.SortCriterion.Relevance  # specifies sorting algorithm
    )

    # Fetch the results from the arXiv network payload
    papers = client.results(search)
    
    # Build a sanitized directory path to safely store papers regarding this topic
    path = os.path.join(PAPER_DIR, topic.lower().replace(" ", "_"))
    
    # Ensure that directory structure exists safely; do nothing if it already exists
    os.makedirs(path, exist_ok=True)
    
    # Setup path to our metadata JSON file
    file_path = os.path.join(path, "papers_info.json")

    # Attempt to load previously saved search queries so they aren't overwritten
    try:
        # Open the json file in read mode
        with open(file_path, "r") as json_file:
            # Parse existing JSON content into dictionary object
            papers_info = json.load(json_file)
    except (FileNotFoundError, json.JSONDecodeError):
        # If the file does not exist or JSON is malformed, fall back to an empty dictionary
        papers_info = {}

    # Initialize a list to track IDs gathered from the current payload
    paper_ids = []
    
    # Iterate through the fetched papers and structure our data object
    for paper in papers:
        # Get the unique identifier of the paper to use as keys and return elements
        paper_id = paper.get_short_id()
        
        # Add the ID to our returning tracking list
        paper_ids.append(paper_id)
        
        # Build a structured dictionary out of the raw arXiv library object
        paper_info = {
            'title': paper.title,
            'authors': [author.name for author in paper.authors],
            'summary': paper.summary,
            'pdf_url': paper.pdf_url,
            'published': str(paper.published.date())
        }
        
        # Add the new paper info to our overarching database dictionary mapped by paper ID
        papers_info[paper_id] = paper_info
    
    # Persist the updated overarching dictionary to the JSON file
    with open(file_path, "w") as json_file:
        # Write the JSON back out to file with readable 2-space indentation
        json.dump(papers_info, json_file, indent=2)
    
    # Broadcast an internal message confirming file saves (visible strictly on server logs)
    print(f"Results are saved in: {file_path}")
    
    # The return type dictates what the MCP Protocol transmits back to the requesting Client
    return paper_ids

@mcp.tool()
def extract_info(paper_id: str) -> str:
    """
    Method-Level Description:
    -------------------------
    This tool extracts detailed caching information regarding a singular paper ID that was previously saved.
    It cycles through all nested topic folders inside the PAPER_DIR root.
    
    Args:
        paper_id (str): The exact arXiv short ID string referencing the paper.
        
    Returns:
        str: A JSON formatted string containing paper metadata if found, or an error/missing message.
    """
    
    # Loop over all items inside the root papers directory
    for item in os.listdir(PAPER_DIR):
        # Create full path reference to the looping item
        item_path = os.path.join(PAPER_DIR, item)
        
        # Validate that the item is a proper subdirectory (a topic folder)
        if os.path.isdir(item_path):
            # Target the JSON cache inside that sub directory
            file_path = os.path.join(item_path, "papers_info.json")
            
            # Check if that cache file actually physically exists
            if os.path.isfile(file_path):
                try:
                    # Open the target file cache in read mode
                    with open(file_path, "r") as json_file:
                        # Deserialize the JSON string data into a Python dictionary
                        papers_info = json.load(json_file)
                        
                        # Check if our exact requested paper ID rests within these keys
                        if paper_id in papers_info:
                            # Upon finding the paper, convert just that object back to string format
                            return json.dumps(papers_info[paper_id], indent=2)
                except (FileNotFoundError, json.JSONDecodeError) as e:
                    # If this particular file is corrupted, print the error to server log and continue on
                    print(f"Error reading {file_path}: {str(e)}")
                    continue
    
    # Reach here if no paper was successfully found across any JSON cache
    return f"There's no saved information related to paper {paper_id}."


if __name__ == "__main__":
    # If file successfully executed directly by Python...
    # Run the server loop utilizing the basic standard IO protocol
    mcp.run(transport='stdio')
