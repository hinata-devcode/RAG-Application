from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional, Dict, Any, Union
from datetime import datetime
import json
import os
import subprocess

router = APIRouter(prefix="/api/v1/logs", tags=["System Logs"])

# --- Core Logic ---

def to_rfc3339(dt_obj):
    """Convert datetime to UTC RFC3339 format: YYYY-MM-DDTHH:MM:SS.sssZ"""
    from datetime import timezone
    if dt_obj.tzinfo is None:
        dt_obj = dt_obj.replace(tzinfo=timezone.utc)
    else:
        dt_obj = dt_obj.astimezone(timezone.utc)
    return dt_obj.strftime('%Y-%m-%dT%H:%M:%S.') + f'{dt_obj.microsecond // 1000:03d}Z'

def fetch_coralogix_logs(query, relative_hours=None, start_time=None, end_time=None):
    """Fetch logs from Coralogix via the local binary executable"""
    import select
    from datetime import timezone
    
    if not os.path.exists("./coralogix-mcp"):
        return {
            "mock_mode": True,
            "message": "Running in MOCK mode - coralogix-mcp binary not found",
            "data": [
                {"timestamp": "2025-12-17T10:30:00.000Z", "level": "ERROR", "message": f"Mock log entry for query: {query}", "service": "payment-service"},
                {"timestamp": "2025-12-17T10:29:55.000Z", "level": "WARN", "message": "Connection timeout to downstream service", "service": "payout-service"},
                {"timestamp": "2025-12-17T10:29:50.000Z", "level": "INFO", "message": "Request processed successfully", "service": "api-gateway"}
            ]
        }
    
    cora_token = os.environ.get("CORA_AUTH_TOKEN")
    if not cora_token:
        return {
            "error": True,
            "message": "CORA_AUTH_TOKEN not configured. Please add it to secrets."
        }
    
    arguments = {"search_string": query}
    
    if relative_hours:
        arguments["relative_hours"] = relative_hours
    elif start_time and end_time:
        arguments["relative_hours"] = 0
        arguments["start_time"] = to_rfc3339(start_time)
        arguments["end_time"] = to_rfc3339(end_time)
    elif start_time:
        arguments["relative_hours"] = 0
        arguments["start_time"] = to_rfc3339(start_time)
        arguments["end_time"] = to_rfc3339(datetime.now(timezone.utc))
    
    init_payload = {
        "jsonrpc": "2.0",
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "razorpayx-logs", "version": "1.0.0"}
        },
        "id": 0
    }
    
    call_payload = {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "params": {
            "name": "search_logs",
            "arguments": arguments
        },
        "id": 1
    }
    
    process = None
    try:
        command = ["./coralogix-mcp", "stdio", "--cora-auth-token", cora_token]
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1
        )
        
        process.stdin.write(json.dumps(init_payload) + "\n")
        process.stdin.flush()
        
        init_response = None
        start_time_wait = datetime.now()
        while (datetime.now() - start_time_wait).seconds < 10:
            if select.select([process.stdout], [], [], 0.5)[0]:
                line = process.stdout.readline()
                if line.strip():
                    try:
                        init_response = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        continue
        
        if not init_response:
            process.kill()
            return {"error": True, "message": "Failed to initialize MCP connection"}
        
        process.stdin.write(json.dumps(call_payload) + "\n")
        process.stdin.flush()
        
        result_response = None
        start_time_wait = datetime.now()
        while (datetime.now() - start_time_wait).seconds < 60:
            if select.select([process.stdout], [], [], 1.0)[0]:
                line = process.stdout.readline()
                if line.strip():
                    try:
                        parsed = json.loads(line)
                        if parsed.get("id") == 1:
                            result_response = parsed
                            break
                    except json.JSONDecodeError:
                        continue
        
        process.stdin.close()
        process.terminate()
        
        if result_response:
            if "result" in result_response:
                return result_response["result"]
            elif "error" in result_response:
                return {"error": True, "message": result_response["error"].get("message", "Unknown error")}
            return result_response
        
        return {"error": True, "message": "No response received from coralogix-mcp within timeout"}
        
    except Exception as e:
        if process:
            process.kill()
        return {"error": True, "message": f"Error executing coralogix-mcp: {str(e)}"}

def analyze_logs_with_ai(logs_data, query_string):
    """Use AI to analyze the logs and provide insights"""
    from routers.chat import get_best_available_llm
    llm_type, client, model = get_best_available_llm()
    
    if not llm_type:
        return "AI analysis unavailable - no LLM configured."
    
    logs_text = json.dumps(logs_data, indent=2) if isinstance(logs_data, (dict, list)) else str(logs_data)
    
    if len(logs_text) > 10000:
        logs_text = logs_text[:10000] + "\n... [truncated]"
    
    system_prompt = """You are a senior SRE/DevOps engineer analyzing system logs. Your task is to:
1. Identify patterns, errors, and anomalies in the logs
2. Explain the root cause of any failures in plain English
3. Provide actionable recommendations
4. Be concise but thorough"""

    user_prompt = f"""Analyze these system logs for query '{query_string}'.

Logs:
{logs_text}

Provide:
1. Summary of what you found
2. Root cause analysis (if errors exist)
3. Recommendations"""

    try:
        if llm_type == "gemini":
            from google.genai import types
            response = client.models.generate_content(
                model=model,
                contents=[types.Content(role="user", parts=[types.Part(text=user_prompt)])],
                config=types.GenerateContentConfig(system_instruction=system_prompt),
            )
            return response.text or "Could not generate analysis."
        
        elif llm_type == "azure_openai":
            from langchain_core.messages import HumanMessage, SystemMessage
            messages = [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
            response = client.invoke(messages)
            return response.content or "Could not generate analysis."
            
    except Exception as e:
        return f"Error during analysis: {str(e)}"
    
    return "Analysis unavailable."

# --- DTOs ---

class LogsRequest(BaseModel):
    query: str
    relative_hours: Optional[int] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None

class LogsResponse(BaseModel):
    logs_data: Dict[str, Any]
    ai_analysis: str


# --- Endpoints ---

@router.post("", response_model=LogsResponse)
async def fetch_and_analyze_logs(request: LogsRequest):
    try:
        logs_result = fetch_coralogix_logs(
            query=request.query,
            relative_hours=request.relative_hours,
            start_time=request.start_time,
            end_time=request.end_time
        )
        
        if logs_result.get("error"):
            ai_analysis = f"Cannot analyze logs due to error: {logs_result.get('message', 'Unknown Error')}"
        else:
            ai_analysis = analyze_logs_with_ai(logs_result, request.query)
            
        return LogsResponse(logs_data=logs_result, ai_analysis=ai_analysis)
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
