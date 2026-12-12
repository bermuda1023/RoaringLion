# RoaringLion Containerization & Enterprise Deployment Guide

RoaringLion ships as standard **OCI Docker images** (`roaringlion-api` with FastAPI + compiled Rust PyO3/Rayon kernel + HiGHS, and `roaringlion-web` with React/Vite + Nginx), so the exact same containers run locally, on **AWS ECS Fargate**, or on **Kubernetes (EKS / AKS / GKE / OpenShift)**.

## 1. Local / On-Prem POC (`docker compose`)
```bash
docker compose up --build
# Frontend: http://localhost:8080
# API Docs: http://localhost:8000/docs
```

## 2. Hosted Commercial SaaS — AWS ECS Fargate (Recommended First)
Best for running RoaringLion as a multi-tenant or dedicated single-tenant SaaS with minimal DevOps overhead:
1. Push images to ECR (`roaringlion-api`, `roaringlion-web`).
2. Store `DATABASE_URL` (RDS Postgres) and optional `MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET` / LLM keys in AWS Secrets Manager.
3. Register `deploy/ecs/task-definition.json` and point an Application Load Balancer to port `80` (`roaringlion-web`) and `/api/*` (`roaringlion-api:8000`).

## 3. Enterprise Client VPC / Self-Hosted — Kubernetes Helm Chart
Best when selling to Tier-1 reinsurers or carriers requiring deployment inside their own EKS / AKS / OpenShift cluster:
```bash
kubectl create secret generic roaringlion-secrets \
  --from-literal=DATABASE_URL="postgresql+psycopg://..."
helm upgrade --install roaringlion ./deploy/helm/roaringlion \
  --set ingress.host=roaringlion.client-corp.internal
```
