import os
import logging

log = logging.getLogger(__name__)

def initialize():
    from dotenv import load_dotenv
    load_dotenv()
    if not os.getenv("RIUS_API_KEY") or os.getenv("RIUS_DISABLED", "false").lower() in ("1", "true", "yes"):
        log.info("Rius is disabled. No key found or explicitly disabled.")
        return
    try:
        import rius
        rius.init(service_name=os.getenv("RIUS_SERVICE_NAME", "askops-rag-101"), capture_content=False)
        log.info("Rius initialized successfully.")
    except Exception:
        log.exception("Failed to initialize Rius. Observability features will be disabled.")

def trace(name):
    def decorator(func):
        try:
            import rius
            return rius.observe(name=name, capture_input=False, capture_output=False)(func)
        except ImportError:
            log.warning("Rius is not installed. The trace decorator will not have any effect.")
            return func
        
    return decorator