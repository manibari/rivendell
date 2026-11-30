# Deliveries

One JSON block records each delivery. A ticket is accepted only when the owner sets `verified_on`.
Use `work_ids` to link tickets, `sources` to name requirement evidence, and `deployments` only for evidenced deployments.

```json
{
  "id": "riv-009-1201",
  "title": "管理中心與開發中心的地基：即時看板、token 入庫、登入、版本關卡",
  "version": "0.4.0",
  "delivered_on": "2026-12-01",
  "verified_on": null,
  "work_ids": [
    "RIV-009",
    "RIV-010",
    "RIV-011",
    "RIV-013",
    "RIV-012",
    "RIV-003"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.3.0",
    "kind": "minor",
    "requirement_source": "TODOS.md#RIV-009"
  }
}
```
