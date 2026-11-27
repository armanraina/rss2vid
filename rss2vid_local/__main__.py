import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Local podcast video review; no uploads")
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
    args = parser.parse_args()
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
        print(f"Open review studio: http://127.0.0.1:{port}/", flush=True)
        uvicorn.run(create_app(args.data, port), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
