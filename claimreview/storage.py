import base64
import binascii
import hashlib
from contextlib import closing
from io import BytesIO

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_REQUEST_BYTES = 34 * 1024 * 1024
MAX_DIMENSION = 4096
MAX_PIXELS = 8_000_000
FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG"}


def prepare_photo(photo):
    try:
        raw = base64.b64decode(photo.content_base64, validate=True)
        if not raw or len(raw) > MAX_IMAGE_BYTES:
            raise ValueError("Photo exceeds size limit")
        with Image.open(BytesIO(raw), formats=tuple(FORMATS.values())) as image:
            if image.format != FORMATS[photo.media_type] or getattr(image, "n_frames", 1) != 1:
                raise ValueError("Photo media type or frame count invalid")
            if (min(image.size) < 32 or max(image.size) > MAX_DIMENSION or
                    image.width * image.height > MAX_PIXELS):
                raise ValueError("Photo dimensions outside limits")
            image.verify()
        with Image.open(BytesIO(raw), formats=tuple(FORMATS.values())) as image:
            # Use a fresh canvas to omit metadata and keep geometry identical across inference and UI.
            oriented = ImageOps.exif_transpose(image).convert("RGBA")
            canvas = Image.new("RGB", oriented.size, "white")
            canvas.paste(oriented, mask=oriented.getchannel("A"))
            normalized = BytesIO()
            canvas.save(normalized, format="PNG")
        return normalized.getvalue(), canvas.width, canvas.height, hashlib.sha256(raw).hexdigest()
    except (UnidentifiedImageError, OSError, binascii.Error, Image.DecompressionBombError,
            SyntaxError, ValueError) as exc:
        raise ValueError("Invalid photo. Use a single JPEG or PNG within the documented limits.") from exc


class EvidenceVersionUnavailable(BotoCoreError):
    fmt = "Evidence storage did not provide a versioned object."


class ObjectStore:
    def __init__(self, settings):
        self.bucket = settings.s3_bucket
        self.require_version = settings.s3_require_version
        self.client = boto3.client(
            "s3", endpoint_url=settings.s3_endpoint,
            config=Config(connect_timeout=3, read_timeout=10, retries={"total_max_attempts": 2},
                          s3={"addressing_style": "path" if settings.s3_endpoint else "auto"}),
        )

    def put(self, key, body):
        response = self.client.put_object(Bucket=self.bucket, Key=key, Body=body, ContentType="image/png")
        version = response.get("VersionId")
        if version == "null":
            version = None
        if self.require_version and not version:
            raise EvidenceVersionUnavailable()
        return version

    def open(self, key, version=None):
        options = {"VersionId": version} if version else {}
        return self.client.get_object(Bucket=self.bucket, Key=key, **options)["Body"]

    def get(self, key, version=None):
        with closing(self.open(key, version)) as body:
            return body.read()

    def ready(self):
        self.client.head_bucket(Bucket=self.bucket)
        if self.require_version and self.client.get_bucket_versioning(Bucket=self.bucket).get("Status") != "Enabled":
            raise EvidenceVersionUnavailable()
