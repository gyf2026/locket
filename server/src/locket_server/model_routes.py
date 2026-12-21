"""Explicit task routing. Probe never falls back to another endpoint."""
import json
from .config import check_consent
from .llm import build_chat_client, build_endpoint_client
from .providers import infer_provider
from .settings import secret_status

TASKS = ("ask", "summary", "organize", "dimensions", "insights")


def route(cfg, task, default):
    if task not in TASKS:
        raise ValueError("未知模型任务")
    ep = cfg.routes.get(task)
    if ep is None:
        return default
    check_consent(cfg)
    return build_endpoint_client(ep)


def client(cfg, task):
    return route(cfg, task, None if task in cfg.routes else build_chat_client(cfg))


def _describe_fallback(fb, primary):
    if fb is None or not fb.configured:
        return {
            "configured": False,
            "host": "",
            "model": "",
            "local": False,
            "provider": "",
            "base_url": "",
            "consent": False,
            "same_endpoint": False,
            "has_key": False,
            "key_hint": "",
            "context_window": 0,
            "output_tokens": 0,
        }
    same_endpoint = bool(
        primary.configured
        and fb.base_url.rstrip("/") == primary.base_url.rstrip("/")
        and fb.api_key_env == primary.api_key_env
    )
    key_info = secret_status(fb.api_key_env)
    return {
        "configured": True,
        "host": fb.host,
        "model": fb.model,
        "local": fb.is_local,
        "provider": fb.provider or infer_provider(fb.base_url),
        "base_url": fb.base_url,
        "consent": bool(fb.consent),
        "same_endpoint": same_endpoint,
        "has_key": bool(key_info["set"]),
        "key_hint": str(key_info["hint"]),
        "context_window": int(fb.context_window),
        "output_tokens": int(fb.output_tokens),
    }


def configured_tasks(cfg):
    """Effective configuration only. No connectivity or credential checks."""
    return {task: cfg.routes.get(task, cfg.llm).configured for task in ("ask", "organize", "summary")}


def describe(cfg):
    result = {}
    for task in TASKS:
        shared = task not in cfg.routes
        ep = cfg.routes.get(task, cfg.llm)
        same_endpoint = bool(
            not shared
            and cfg.llm.configured
            and ep.base_url.rstrip("/") == cfg.llm.base_url.rstrip("/")
            and ep.api_key_env == cfg.llm.api_key_env
        )
        result[task] = {
            "configured": ep.configured,
            "host": ep.host,
            "model": ep.model,
            "local": ep.is_local,
            "shared": shared,
            "provider": ep.provider or infer_provider(ep.base_url),
            "base_url": ep.base_url,
            "consent": bool(ep.consent),
            "same_endpoint": same_endpoint,
            "has_key": bool(ep.api_key()),
            "context_window": int(ep.context_window),
            "output_tokens": int(ep.output_tokens),
            "fallback": _describe_fallback(ep.fallback, ep),
        }
    return result


def probe(chat):
    # Synthetic data only. Test each protocol independently; never execute model tool calls or fall back.
    target = getattr(chat, "primary", chat)
    result = {}
    for kind in ("text", "json", "tools"):
        try:
            if kind == "tools":
                tool = {"type": "function", "function": {"name": "ping", "description": "Test",
                        "parameters": {"type": "object", "properties": {}}}}
                reply = target.chat([{"role": "user", "content": "Call ping once."}], tools=[tool])
                ok = len(reply.tool_calls) == 1 and reply.tool_calls[0].name == "ping" and reply.tool_calls[0].arguments == {}
            else:
                expected = "ok" if kind == "text" else '{"ok":true}'
                reply = target.chat([{"role": "user", "content": "Reply only with " + expected}])
                ok = (reply.content or "").strip() == expected if kind == "text" else json.loads(reply.content) == {"ok": True}
            result[kind] = "verified" if ok else "unverified"
        except Exception:
            result[kind] = "unverified"
    return result


def configure(sub):
    parser = sub.add_parser("model-routes", help="查看任务路由，显式测试文本、JSON 和工具调用")
    parser.add_argument("--probe", choices=TASKS)
    parser.set_defaults(func=run)


def run(args, cfg):
    report = describe(cfg)
    if args.probe:
        chat = client(cfg, args.probe)
        if chat is None:
            raise ValueError("该任务未配置模型")
        report[args.probe]["probe"] = probe(chat)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0
