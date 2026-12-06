# Georgia DemandCast
Private initialization package for the independent Georgian national electricity demand project. Owner: Giorgi Khorbaladze. The local historical dashboard reads only validated workbook observations.
```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m src.manifest --write   # first run only: private manifest in data/manifest/
python -m src.manifest --check
python src/ingest.py
python -m unittest discover -s tests -v
streamlit run app.py
```
Private inputs are included only in the owner package. Never upload the whole zip to GitHub. The supplied .gitignore excludes all raw data, derived data and design assets. Create an empty private repository, then initialize and push the code from this directory. Use PRs for all subsequent development.
