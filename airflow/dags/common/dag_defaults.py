from datetime import timedelta


def default_args():
    return {
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
    }
