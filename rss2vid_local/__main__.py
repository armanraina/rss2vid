import argparse
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local podcast video review with optional YouTube upload")
    parser.add_argument("--data", type=Path, default=Path(".rss2vid"))
    sub = parser.add_subparsers(dest="action")
    sub.add_parser("doctor")
    model = sub.add_parser("model-download")
    model.add_argument("--consent", action="store_true",
                       help="Consent to a one-time public model download (~486 MB), not hosted inference")
    speakers = sub.add_parser("speaker-model-download")
    speakers.add_argument("--consent", action="store_true",
                          help="Consent to public local speaker models (~47 MB); no account or hosted inference")
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--open-browser", action="store_true",
                       help="Open the studio in the default browser once this server is listening")
    serve.add_argument("--stop-on-enter", action="store_true", help="Press Enter in the launcher to stop")
    args = parser.parse_args(argv)
    args.data.mkdir(parents=True, exist_ok=True)
    if args.action == "doctor":
        from .media import capabilities
        import json
        print(json.dumps(capabilities(), indent=2))
    elif args.action in ("model-download", "speaker-model-download"):
        if not args.consent:
            parser.error("Explicit --consent required for first-time model download")
        if args.action == "speaker-model-download":
            from .speakers import download_speaker_models as download_model
        else:
            from .pipeline import download_model
        print("Downloading public local model; no audio or transcript is sent.")
        print(download_model(args.data.resolve()))
    else:
        import uvicorn
        from .api import create_app
        port = getattr(args, "port", 8765)
        if not 1 <= port <= 65535:
            parser.error("Choose a port between 1 and 65535")
        url = f"http://127.0.0.1:{port}/"

        class StudioServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets)
                if self.started:
                    print(f"Review studio: {url}", flush=True)
                    if getattr(args, "stop_on_enter", False):
                        import os
                        import sys
                        import threading

                        def wait_for_enter():
                            # Raw console/pipe input; don't hold Python's buffered stdin lock at shutdown.
                            while char := os.read(sys.stdin.fileno(), 1):
                                if char in (b"\r", b"\n"):
                                    self.should_exit = True
                                    break

                        print("Leave this window open. Press Enter here to stop Studio.", flush=True)
                        threading.Thread(target=wait_for_enter, daemon=True).start()
                    if getattr(args, "open_browser", False):
                        import webbrowser
                        webbrowser.open_new_tab(url)

        server = StudioServer(uvicorn.Config(create_app(args.data, port), host="127.0.0.1",
                                             port=port, log_level="warning",
                                             timeout_graceful_shutdown=5 if getattr(args, "stop_on_enter", False) else None))
        server.run()
        if not server.started:
            raise SystemExit("Studio did not start. Check the message above and close any launcher using this data.")


if __name__ == "__main__":
    main()
