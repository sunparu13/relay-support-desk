"""Use the same Kaggle snapshot as the notebook and reference reports."""
import shutil
from pathlib import Path

from ticket_data import DEFAULT_CSV


def download():
    target = Path(DEFAULT_CSV)
    if target.exists():
        print(f"Using {target}")
        return
    handle = "tobiasbueck/multilingual-customer-support-tickets/versions/14"
    source = Path.home() / ".cache/kagglehub/datasets" / handle / target.name
    if not source.exists():
        import kagglehub
        folder = kagglehub.dataset_download(handle)
        source = Path(folder) / target.name
    target.parent.mkdir(exist_ok=True)
    shutil.copyfile(source, target)
    print(f"Saved {target}")


if __name__ == "__main__":
    download()
