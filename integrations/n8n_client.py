from __future__ import annotations

import os
from typing import Any, Dict

import aiohttp


class N8NClient:
    def __init__(self) -> None:
        self.base_url = os.getenv("N8N_BASE_URL", "http://localhost:5678").rstrip("/")
        self.api_key = os.getenv("N8N_API_KEY", "")

    def _headers(self) -> Dict[str, str]:
        return {"X-N8N-API-KEY": self.api_key, "Content-Type": "application/json"}

    async def list_workflows(self) -> Dict[str, Any]:
        return await self._get("/api/v1/workflows")

    async def run_workflow(self, workflow_id: str) -> Dict[str, Any]:
        return await self._post(f"/api/v1/workflows/{workflow_id}/run", {})

    async def create_workflow(self, workflow_json: Dict[str, Any]) -> Dict[str, Any]:
        return await self._post("/api/v1/workflows", workflow_json)

    async def update_workflow(self, workflow_id: str, workflow_json: Dict[str, Any]) -> Dict[str, Any]:
        return await self._patch(f"/api/v1/workflows/{workflow_id}", workflow_json)

    async def get_execution_status(self, execution_id: str) -> Dict[str, Any]:
        return await self._get(f"/api/v1/executions/{execution_id}")

    async def _get(self, path: str) -> Dict[str, Any]:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{self.base_url}{path}", headers=self._headers()) as response:
                response.raise_for_status()
                return await response.json()

    async def _post(self, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self.base_url}{path}", headers=self._headers(), json=payload) as response:
                response.raise_for_status()
                return await response.json()

    async def _patch(self, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        async with aiohttp.ClientSession() as session:
            async with session.patch(f"{self.base_url}{path}", headers=self._headers(), json=payload) as response:
                response.raise_for_status()
                return await response.json()
