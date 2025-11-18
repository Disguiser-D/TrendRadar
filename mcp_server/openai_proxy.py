"""
Proxy for OpenAI Responses API supporting tool calls.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Dict, List

import requests

logger = logging.getLogger(__name__)


class OpenAIProxy:
    def __init__(
        self,
        api_base: str,
        api_key: str,
        model: str,
        tools: Dict[str, Dict[str, Any]],
        executor: Callable[[str, Dict[str, Any]], Any],
    ):
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.tools = tools
        self.executor = executor

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def run(self, user_message: str, system_prompt: str, tool_schema: List[Dict[str, Any]]) -> Dict[str, Any]:
        try:
            result = self._run_responses_api(user_message, system_prompt, tool_schema)
            result.setdefault("mode", "responses")
            return result
        except RuntimeError as exc:
            message = str(exc)
            if "submit_tool_outputs" in message or "Invalid URL" in message:
                logger.warning("Responses API submit_tool_outputs 失败，切换到 chat.completions: %s", exc)
                fallback = self._run_chat_completions(user_message, system_prompt, tool_schema)
                fallback.setdefault("mode", "chat_completions")
                return fallback
            raise

    def _run_responses_api(
        self, user_message: str, system_prompt: str, tool_schema: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        payload = {
            "model": self.model,
            "input": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "tools": tool_schema,
        }
        resp = requests.post(f"{self.api_base}/responses", headers=self._headers(), json=payload, timeout=60)
        if resp.status_code >= 400:
            raise RuntimeError(f"OpenAI Responses error: {resp.status_code} {resp.text}")

        data = resp.json()
        steps: List[Dict[str, Any]] = []

        while True:
            status = data.get("status")
            output_calls = self._extract_function_calls(data.get("output") or [])
            if status == "completed" and output_calls:
                data = self._submit_tool_outputs(data["id"], output_calls, steps)
                continue
            if status == "completed":
                answer = self._extract_answer(data)
                return {"answer": answer, "steps": steps, "raw": data}

            required = (data.get("required_action") or {}).get("submit_tool_outputs")
            if not required:
                return {"answer": "", "steps": steps, "raw": data}

            outputs = []
            for call in required.get("tool_calls", []):
                fn = call.get("function", {})
                name = fn.get("name")
                arguments = self._parse_arguments(fn.get("arguments"))
                result = self.executor(name, arguments)
                steps.append({"tool": name, "arguments": arguments, "output": result})
                outputs.append(
                    {
                        "tool_call_id": call.get("id"),
                        "output": json.dumps(result, ensure_ascii=False),
                    }
                )

            submit_resp = requests.post(
                f"{self.api_base}/responses/{data['id']}/submit_tool_outputs",
                headers=self._headers(),
                json={"tool_outputs": outputs},
                timeout=60,
            )
            if submit_resp.status_code >= 400:
                raise RuntimeError(
                    f"OpenAI Responses submit_tool_outputs error: {submit_resp.status_code} {submit_resp.text}"
                )
            data = submit_resp.json()

    def _run_chat_completions(
        self, user_message: str, system_prompt: str, tool_schema: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]
        steps: List[Dict[str, Any]] = []
        raw_history: List[Dict[str, Any]] = []

        for _ in range(6):
            payload = {
                "model": self.model,
                "messages": messages,
                "tools": tool_schema,
                "tool_choice": "auto",
            }
            resp = requests.post(
                f"{self.api_base}/chat/completions",
                headers=self._headers(),
                json=payload,
                timeout=60,
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Chat completions error: {resp.status_code} {resp.text}")

            data = resp.json()
            raw_history.append(data)
            choices = data.get("choices") or []
            if not choices:
                continue
            message = choices[0].get("message") or {}
            tool_calls = message.get("tool_calls") or []
            if tool_calls:
                assistant_call_message = {
                    "role": "assistant",
                    "content": message.get("content") or "",
                    "tool_calls": tool_calls,
                }
                messages.append(assistant_call_message)
                for call in tool_calls:
                    fn = call.get("function", {})
                    name = fn.get("name")
                    arguments = self._parse_arguments(fn.get("arguments"))
                    result = self.executor(name, arguments)
                    steps.append({"tool": name, "arguments": arguments, "output": result})
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id"),
                            "content": json.dumps(result, ensure_ascii=False),
                        }
                    )
                continue

            answer = message.get("content", "")
            return {"answer": (answer or "").strip(), "steps": steps, "raw": raw_history}

        raise RuntimeError("chat.completions 未能在限定轮次内完成工具调用")

    def _submit_tool_outputs(self, response_id: str, calls: List[Dict[str, Any]], steps: List[Dict[str, Any]]):
        outputs = []
        for call in calls:
            name = call.get("name")
            arguments = call.get("arguments") or {}
            result = self.executor(name, arguments)
            steps.append({"tool": name, "arguments": arguments, "output": result})
            outputs.append(
                {
                    "tool_call_id": call.get("id"),
                    "output": json.dumps(result, ensure_ascii=False),
                }
            )

        submit_resp = requests.post(
            f"{self.api_base}/responses/{response_id}/submit_tool_outputs",
            headers=self._headers(),
            json={"tool_outputs": outputs},
            timeout=60,
        )
        if submit_resp.status_code >= 400:
            raise RuntimeError(
                f"OpenAI Responses submit_tool_outputs error: {submit_resp.status_code} {submit_resp.text}"
            )
        return submit_resp.json()

    @staticmethod
    def _parse_arguments(arguments: Any) -> Dict[str, Any]:
        if not arguments:
            return {}
        if isinstance(arguments, dict):
            return arguments
        try:
            return json.loads(arguments)
        except Exception:
            return {}

    def _extract_function_calls(self, output: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        calls = []
        for item in output:
            if item.get("type") == "function_call":
                calls.append(
                    {
                        "id": item.get("call_id") or item.get("id"),
                        "name": item.get("name"),
                        "arguments": self._parse_arguments(item.get("arguments")),
                    }
                )
        return calls

    @staticmethod
    def _extract_answer(data: Dict[str, Any]) -> str:
        output = data.get("output") or []
        texts = []
        for item in output:
            if item.get("role") == "assistant":
                for content in item.get("content", []):
                    if content.get("type") == "output_text":
                        texts.append(content.get("text", ""))
        return "\n".join(texts).strip()
