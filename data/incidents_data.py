"""Synthetic incident dataset (10 incidents, INC-101 through INC-110).

NOTE: All incident records, logs, service metrics, and outcomes in this module
are 100% synthetic data created for testing and demonstration of OpsLore.
"""

from __future__ import annotations

SYNTHETIC_NOTICE = "All incident data is synthetic."

SYNTHETIC_INCIDENTS: list[dict] = [
    {
        "id": "INC-101",
        "service": "orders-api",
        "type": "latency",
        "summary": "orders-api p99 checkout latency spiked to 4.2s during flash sale traffic surge",
        "error_log": (
            "2026-11-04T14:12:08Z ERROR [orders-api] UpstreamTimeoutError: checkout handler exceeded 3000ms SLA\n"
            "  at orders.handlers.checkout.submit_order (checkout.py:184)\n"
            "  at orders.middleware.slo_guard.track_latency (slo_guard.py:52)"
        ),
        "fix": "Scale replicas from 4 to 8 and enable HPA burst capacity",
        "root_cause": "CPU saturation across 4 pods under 2.4x flash-sale request concurrency; heap healthy at 60%",
        "outcome": "success",
        "conditions": {
            "traffic_x": 2.4,
            "memory_pct": 60,
            "version": "v2.4",
            "region": "ap-south",
        },
        "timestamp": "2026-11-04T14:35:00Z",
        "synthetic": True,
    },
    {
        "id": "INC-102",
        "service": "orders-api",
        "type": "latency",
        "summary": "orders-api p99 latency degraded to 5.8s under normal traffic with memory near saturation",
        "error_log": (
            "2026-11-12T09:41:22Z ERROR [orders-api] EventLoopBlockedError: GC pause 1840ms on worker-03\n"
            "  at orders.cache.promo_index.get_active_rules (promo_index.py:97)\n"
            "  at orders.handlers.checkout.price_cart (checkout.py:141)"
        ),
        "fix": "Scale replicas from 4 to 8",
        "root_cause": "Unbounded in-memory promo cache leak kept pod memory at 98%; scaling replicas did not stop GC thrashing",
        "outcome": "failed",
        "conditions": {
            "traffic_x": 1.0,
            "memory_pct": 98,
            "version": "v2.4",
            "region": "ap-south",
        },
        "timestamp": "2026-11-12T10:15:00Z",
        "synthetic": True,
    },
    {
        "id": "INC-103",
        "service": "orders-api",
        "type": "oom",
        "summary": "orders-api pods crash-looping with OOMKilled (exit code 137) after promo serializer update",
        "error_log": (
            "2026-11-14T03:05:19Z CRITICAL [orders-api] MemoryError: failed to allocate 268435456 bytes for cart snapshot\n"
            "  at orders.cache.promo_index.rebuild_snapshot (promo_index.py:210)\n"
            "  at orders.worker.refresh_loop (worker.py:64)"
        ),
        "fix": "Disable unbounded promo cache preload and roll pods with 2Gi heap cap",
        "root_cause": "Promo serializer retained stale object graphs per tenant without LRU eviction",
        "outcome": "success",
        "conditions": {
            "traffic_x": 1.2,
            "memory_pct": 94,
            "version": "v2.4",
            "region": "ap-south",
        },
        "timestamp": "2026-11-14T03:40:00Z",
        "synthetic": True,
    },
    {
        "id": "INC-104",
        "service": "payments-api",
        "type": "latency",
        "summary": "payments-api settlement webhook queue backed up causing 3.1s p95 latency",
        "error_log": (
            "2026-11-18T17:22:10Z WARN [payments-api] QueueBacklogException: 14200 pending events in webhook_dispatch\n"
            "  at payments.webhooks.dispatcher.flush_batch (dispatcher.py:118)\n"
            "  at payments.workers.settlement.run_cycle (settlement.py:73)"
        ),
        "fix": "Increase webhook worker concurrency from 8 to 24 and drain retry queue",
        "root_cause": "Traffic spike doubled incoming payment confirmations while worker pool stayed static at 8",
        "outcome": "success",
        "conditions": {
            "traffic_x": 2.1,
            "memory_pct": 58,
            "version": "v3.1",
            "region": "us-east",
        },
        "timestamp": "2026-11-18T17:55:00Z",
        "synthetic": True,
    },
    {
        "id": "INC-105",
        "service": "payments-api",
        "type": "latency",
        "summary": "payments-api authorization latency spiked due to slow downstream fraud scoring RPC",
        "error_log": (
            "2026-11-22T20:04:44Z ERROR [payments-api] DownstreamLatencyError: fraud-scorer RPC took 2780ms\n"
            "  at payments.clients.fraud_rpc.evaluate (fraud_rpc.py:89)\n"
            "  at payments.handlers.authorize.capture (authorize.py:165)"
        ),
        "fix": "Enable circuit breaker with 900ms soft timeout on fraud-scorer client",
        "root_cause": "Downstream fraud service degraded; circuit breaker cut p99 by 40% but 6% of high-value checks fell back to manual review",
        "outcome": "partial",
        "conditions": {
            "traffic_x": 3.0,
            "memory_pct": 72,
            "version": "v3.1",
            "region": "eu-west",
        },
        "timestamp": "2026-11-22T20:45:00Z",
        "synthetic": True,
    },
    {
        "id": "INC-106",
        "service": "payments-api",
        "type": "db-pool",
        "summary": "payments-api exhausted PostgreSQL connection pool during ledger reconciliation",
        "error_log": (
            "2026-11-25T11:30:02Z ERROR [payments-api] PoolExhaustedError: QueuePool limit of size 50 overflow 10 reached\n"
            "  at sqlalchemy.pool.impl.QueuePool._do_get (impl.py:256)\n"
            "  at payments.ledger.reconcile.lock_batch (reconcile.py:102)"
        ),
        "fix": "Raise Postgres max_connections to 500 directly without PgBouncer",
        "root_cause": "Direct high-connection count caused severe Postgres lock contention and context-switch thrashing",
        "outcome": "failed",
        "conditions": {
            "traffic_x": 2.8,
            "memory_pct": 65,
            "version": "v3.0",
            "region": "us-east",
        },
        "timestamp": "2026-11-25T12:10:00Z",
        "synthetic": True,
    },
    {
        "id": "INC-107",
        "service": "auth-service",
        "type": "oom",
        "summary": "auth-service token validator pods hit 91% memory and restarted under OOM pressure",
        "error_log": (
            "2026-11-29T06:15:33Z CRITICAL [auth-service] OutOfMemoryError: Java heap space in JWKSKeyRingCache\n"
            "  at auth.jwt.JWKSKeyRingCache.put (JWKSKeyRingCache.java:148)\n"
            "  at auth.filter.BearerTokenFilter.doFilter (BearerTokenFilter.java:81)"
        ),
        "fix": "Flush stale JWKS key cache and enforce 5000-entry bounded LRU with 1.5Gi container limit",
        "root_cause": "Key rotation test left thousands of expired public keys pinned in non-evicting cache",
        "outcome": "success",
        "conditions": {
            "traffic_x": 1.5,
            "memory_pct": 91,
            "version": "v1.8",
            "region": "us-east",
        },
        "timestamp": "2026-11-29T06:42:00Z",
        "synthetic": True,
    },
    {
        "id": "INC-108",
        "service": "auth-service",
        "type": "latency",
        "summary": "auth-service login endpoint latency rose to 1.9s on eu-west edge POPs",
        "error_log": (
            "2026-12-02T13:48:11Z WARN [auth-service] RedisReadTimeoutError: session-shard-02 read exceeded 800ms\n"
            "  at auth.sessions.redis_store.fetch_session (redis_store.py:76)\n"
            "  at auth.handlers.login.authenticate (login.py:112)"
        ),
        "fix": "Restart Redis session shard-02 during transient spike",
        "root_cause": "Latency returned to baseline before verification trace completed; suspected transient AZ network jitter",
        "outcome": "unverified",
        "conditions": {
            "traffic_x": 1.8,
            "memory_pct": 54,
            "version": "v1.9",
            "region": "eu-west",
        },
        "timestamp": "2026-12-02T14:05:00Z",
        "synthetic": True,
    },
    {
        "id": "INC-109",
        "service": "search-indexer",
        "type": "oom",
        "summary": "search-indexer bulk ingestion workers killed by kernel OOM during catalog reindex",
        "error_log": (
            "2026-12-05T02:19:45Z CRITICAL [search-indexer] ContainerOOMKilled: RSS 7.98Gi exceeded 8Gi cgroup limit\n"
            "  at indexer.bulk.batch_loader.read_ndjson_chunk (batch_loader.py:134)\n"
            "  at indexer.pipeline.consumer.process_partition (consumer.py:88)"
        ),
        "fix": "Bump JVM Xmx to 8G without reducing bulk batch_size",
        "root_cause": "Raising Xmx compressed off-heap Lucene buffer headroom and OOMKill recurred after 12 minutes",
        "outcome": "failed",
        "conditions": {
            "traffic_x": 1.4,
            "memory_pct": 96,
            "version": "v4.2",
            "region": "us-east",
        },
        "timestamp": "2026-12-05T02:50:00Z",
        "synthetic": True,
    },
    {
        "id": "INC-110",
        "service": "search-indexer",
        "type": "latency",
        "summary": "search-indexer query and update lag exceeded 15s during merchant catalog backfill",
        "error_log": (
            "2026-12-08T16:11:04Z ERROR [search-indexer] IndexingLagError: shard refresh queue depth 9400 > threshold 2000\n"
            "  at indexer.merge.segment_scheduler.throttle_check (segment_scheduler.py:121)\n"
            "  at indexer.api.bulk_ingest.handle_batch (bulk_ingest.py:67)"
        ),
        "fix": "Throttle backfill rate to 200 docs/sec and pause background segment merge",
        "root_cause": "Aggressive bulk backfill starved live query threads for disk IOPS while memory stayed normal at 62%",
        "outcome": "success",
        "conditions": {
            "traffic_x": 2.6,
            "memory_pct": 62,
            "version": "v4.2",
            "region": "us-east",
        },
        "timestamp": "2026-12-08T16:40:00Z",
        "synthetic": True,
    },
]
