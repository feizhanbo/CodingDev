"""FIFO admission. Only explicitly isolated ordinary jobs may share slots."""


def available(jobs, slots):
    active = [job for job in jobs if job["status"] in {"running", "queued"}]
    if any(not job.get("managed") for job in active):
        return 0
    return max(0, slots - len(active))


def waiting(jobs):
    return sorted((j for j in jobs if j["status"] == "waiting"), key=lambda j: j["created_at"])
