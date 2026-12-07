"""Opt-in benchmark ASGI entry point for timing GET /api/player inside Django."""
import json
import time

from django.db import connection

from config.asgi import application as cosound_application
from app.api import api


operation = api.default_router.path_operations["/player"].operations[0]
original_run = operation.run
original_view = operation.view_func


def timed_view(request, **kwargs):
    trace = request.scope["state_trace"]
    trace["view_start"] = time.time()
    try:
        return original_view(request, **kwargs)
    finally:
        trace["view_end"] = time.time()


def timed_operation(request, **kwargs):
    trace = request.scope["state_trace"]
    trace["api_start"] = time.time()

    def time_query(execute, sql, params, many, context):
        start = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            trace["query_count"] += 1
            trace["query_seconds"] += time.perf_counter() - start

    try:
        with connection.execute_wrapper(time_query):
            return original_run(request, **kwargs)
    finally:
        trace["api_end"] = time.time()


async def application(scope, receive, send):
    if scope["type"] != "http" or scope["path"] not in ("/api/player", "/player"):
        return await cosound_application(scope, receive, send)
    trace = {"arrival": time.time(), "query_count": 0, "query_seconds": 0}
    label = dict(scope["headers"]).get(b"x-bench-receiver", b"")
    if label.isdigit() and len(label) < 9:
        trace["receiver"] = int(label) + 1
    scope["state_trace"] = trace

    async def timed_response(message):
        if message["type"] == "http.response.start":
            trace["response_start"] = time.time()
            trace["status"] = message["status"]
        await send(message)

    try:
        return await cosound_application(scope, receive, timed_response)
    finally:
        trace["end"] = time.time()
        print("STATE_TIMING", json.dumps(trace), flush=True)


operation.run = timed_operation
operation.view_func = timed_view
