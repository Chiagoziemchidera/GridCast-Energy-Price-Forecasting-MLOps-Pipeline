$ErrorActionPreference = "Continue"
Write-Host "WSL distributions"
wsl --list --verbose
Write-Host "Docker client and server"
docker version
Write-Host "Docker Compose"
docker compose version
Write-Host "PostgreSQL port"
Test-NetConnection localhost -Port 5434
