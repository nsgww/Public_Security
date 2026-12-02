import aiortc
import av

print("aiortc", aiortc.__version__)
print("av", av.__version__)
try:
    import aiohttp

    print("aiohttp", aiohttp.__version__)
except Exception as exc:
    print("aiohttp missing", type(exc).__name__, exc)
