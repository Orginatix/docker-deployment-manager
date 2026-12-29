# Docker Deploy & Auto-Rollback Manager

A dashboard that deploys Docker apps using blue-green deployment and rolls back when health checks fail.

## Features
- Register apps (image, port, health endpoint)
- Pull, start and stop containers through the Docker Engine API
- Deployment history with versions, times, status and logs
- Blue-green switching through Nginx
- Automatic and manual rollback

## Architecture
- `manager/`: FastAPI service, SQLite database and dashboard
- `nginx` container: reverse proxy, config rewritten by the manager
- `demo/`: test app with working and broken builds

Requires Docker

## Run
    docker build -t demo:v1 --build-arg VERSION=1 demo
    docker build -t demo:v2 --build-arg VERSION=2 demo
    docker build -t demo:broken --build-arg VERSION=3 --build-arg BROKEN=1 demo
    docker compose up -d --build

Dashboard: http://localhost:8000

## Demo
1. Register `demo`, image `demo:v1`, port `5000`, health `/health`; click Deploy.
2. Open http://demo.localhost:8080 (shows version 1).
3. Deploy `demo:v2`: traffic switches after health checks.
4. Deploy `demo:broken`: it fails and version 2 keeps serving.
5. Click "Roll back to this" on the v1 entry.

A "pull failed, trying local image" log line is normal for the demo images.

## Flow
pull -> start new container -> 3 passing checks -> switch Nginx -> observe 30 s -> stop old
Failure before the switch: old version keeps serving. After it: traffic is switched back.

## Limits
No authentication; ports are bound to localhost only. The manager has the Docker socket
(root-equivalent), and deployed apps share its network, so deploy only trusted images.


