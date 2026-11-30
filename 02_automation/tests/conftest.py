import os
from pathlib import Path

# tests must not depend on the developer's local .env (python-dotenv >= 1.2)
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
# ...nor on their private profile.json: prompts are built from the example
os.environ["PROFILE_FILE"] = str(
    Path(__file__).resolve().parents[2] / "01_assets" / "profile.example.json"
)
