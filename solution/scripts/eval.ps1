# Lance le harness du jury contre l'API locale et garde les résultats horodatés.
# Usage (racine du dépôt, venv actif, API lancée dans un autre terminal) :
#     .\solution\scripts\eval.ps1
$stamp = Get-Date -Format "yyyyMMdd-HHmm"
python eval/evaluate.py --questions eval/questions_dev.jsonl --config eval/eval_config.json `
  --db data/hris/mednumtrust_hr.db --endpoint http://localhost:8000 --team netro --out "results/$stamp/"
Get-ChildItem "results/$stamp" -Filter *.md | Select-Object -First 1 | Get-Content -TotalCount 20
