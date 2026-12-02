# `services` folder

This folder contains **all the backend services** (APIs and background workers) related to the company for the cross-functional AI Engineering project.

Each subfolder inside `services/` must correspond to **one specific service** (for example: `admin-api`, `data-processor-worker`) and include its own technical and functional documentation.

- **Main purpose**: to centralize all the backend logic, APIs, and queue consumers that support the company's use cases.
- **Recommendation**: document in this file (or in sub-READMEs) the services you add, their objective, the technology used, and how to run them.

## Background job runs

`job_runner.py` manages the `public.job_runs` state and atomic processing claim. Its migration enables row-level security, so the scheduler must connect with an authorized backend database role. Processing rows older than 30 minutes are marked failed on the next claim, matching the existing pipeline lock timeout.

> _Spanish version: [README.es.md](./README.es.md)._
