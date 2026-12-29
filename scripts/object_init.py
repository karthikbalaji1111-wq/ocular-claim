from claimreview.config import Settings
from claimreview.storage import ObjectStore
from botocore.exceptions import ClientError
import time


def main():
    store = ObjectStore(Settings())
    last = None
    for _ in range(25):
        try:
            store.ready()
            return
        except ClientError as exc:
            if exc.response["Error"]["Code"] in {"404", "NoSuchBucket", "NotFound"}:
                store.client.create_bucket(Bucket=store.bucket)
                return
            last = exc
        except OSError as exc:
            last = exc
        except Exception as exc:
            last = exc
        time.sleep(2)
    raise RuntimeError("Object storage initialization failed") from last


if __name__ == "__main__":
    main()
