"""Fetcher package for retrieving full job details and descriptions."""

from jobagent.fetcher.client import FetchOutcome, fetch_job_url
from jobagent.fetcher.runner import process_unfetched_jobs

__all__ = ["FetchOutcome", "fetch_job_url", "process_unfetched_jobs"]
