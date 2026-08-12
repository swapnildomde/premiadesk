#!/usr/bin/env python3
"""Run the Option Selling Dashboard."""

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "backend.main:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8765")),
        reload=os.getenv("RELOAD", "0") == "1",
    )
