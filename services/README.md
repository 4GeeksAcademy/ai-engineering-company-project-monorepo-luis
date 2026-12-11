# `services` folder

This folder contains **all the backend services** (APIs and background workers) related to the company for the cross-functional AI Engineering project.

Each subfolder inside `services/` must correspond to **one specific service** (for example: `admin-api`, `data-processor-worker`) and include its own technical and functional documentation.

- **Main purpose**: to centralize all the backend logic, APIs, and queue consumers that support the company's use cases.
- **Recommendation**: document in this file (or in sub-READMEs) the services you add, their objective, the technology used, and how to run them.

## Background job runs

`job_runner.py` manages the `public.job_runs` state and atomic processing claim. Its migration enables row-level security, so the scheduler must connect with an authorized backend database role. A `processing` row is not automatically released based on age. After an abrupt termination, an operator must verify that both the job and its pipeline subprocess have stopped before marking the row `failed` with a finish time and error. The scheduler supervises shutdown but does not automatically clear locks after host failure.

> _Spanish version: [README.es.md](./README.es.md)._
