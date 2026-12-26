"""Write the synthetic test archive and results to a folder (CI browser check; no real data)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_dashboard import synthetic_archive, synthetic_results  # noqa: E402

out = Path(sys.argv[1])
(out / "results").mkdir(parents=True, exist_ok=True)
(out / "demand.csv").write_text(synthetic_archive(drop={("2024-06-10", 5), ("2024-06-10", 6)}), newline="")
synthetic_results(out / "results")
print(out)
