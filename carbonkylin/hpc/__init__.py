"""Offline MCP facade and separately gated HPC adapters."""
from .protocol import CLUSTER, LOCAL, MCPCompute, ToolSession, serve_stdio
from .registry import Registry, Software, fingerprint
from .slurm import SlurmGateway, UncertainSubmission, parse_accounting

__all__ = [
    "MCPCompute", "ToolSession", "serve_stdio", "CLUSTER", "LOCAL",
    "Registry", "Software", "fingerprint", "SlurmGateway",
    "UncertainSubmission", "parse_accounting",
]
