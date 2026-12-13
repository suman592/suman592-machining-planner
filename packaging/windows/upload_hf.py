"""Upload the tested Windows installer to a private Hugging Face repo (always-available download).

Usage: python upload_hf.py <installer.exe> <git sha>; needs HF_TOKEN (write) in the environment.
"""
import os
import sys

from huggingface_hub import HfApi


def main(exe: str, sha: str) -> None:
    api = HfApi(token=os.environ["HF_TOKEN"])
    repo = f"{api.whoami()['name']}/machining-planner-desktop"
    api.create_repo(repo, repo_type="model", private=True, exist_ok=True)
    name = os.path.basename(exe)
    for target in (name, "MachiningPlanner-Setup-latest.exe"):
        api.upload_file(path_or_fileobj=exe, path_in_repo=target, repo_id=repo, repo_type="model",
                        commit_message=f"installer {name} ({sha[:7]})")
    print(f"Uploaded: https://huggingface.co/{repo}/resolve/main/MachiningPlanner-Setup-latest.exe")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
