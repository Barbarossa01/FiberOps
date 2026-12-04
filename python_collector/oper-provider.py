import time
import signal
import sys
import sysrepo

XML_PATH = "/tmp/operational-state.xml"
MODULE_NAME = "pon-olt"
XPATH = "/pon-olt:olt"

running = True

def handle_sigterm(signum, frame):
    global running
    running = False

def oper_data_cb(event, req_id, xpath, parent, priv):
    try:
        with open(XML_PATH, "r", encoding="utf-8") as f:
            xml_str = f.read()
        ctx = priv["ctx"]
        return ctx.parse_data_mem(xml_str, "xml", parse_only=True)
    except Exception as e:
        print(f"[oper_provider] Error: {e}", file=sys.stderr)
        return None

def main():
    signal.signal(signal.SIGINT, handle_sigterm)
    signal.signal(signal.SIGTERM, handle_sigterm)

    with sysrepo.SysrepoConnection() as conn:
        with conn.start_session("operational") as sess:
            ctx = conn.get_ly_ctx()
            sess.subscribe_oper_data_request(
                MODULE_NAME,
                XPATH,
                oper_data_cb,
                priv={"ctx": ctx},
            )
            print(f"[oper_provider] Serving operational state for {XPATH}...")
            while running:
                time.sleep(1)

if __name__ == "__main__":
    main()