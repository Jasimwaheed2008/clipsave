Set-Location $PSScriptRoot
".venv/", "__pycache__/", "cookies*", ".env", "*.log" | Set-Content .gitignore
git rm --cached --quiet --ignore-unmatch cookies.txt
git add -A
git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
    git commit -m "Update $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
    if ($LASTEXITCODE -ne 0) { Write-Host "Commit fail hua."; exit 1 }
}
git push -u origin main
if ($LASTEXITCODE -eq 0) { Write-Host "Push ho gaya." } else { Write-Host "Push fail hua. Upar wala error dekhein." }
