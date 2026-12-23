"""
Optional AWS S3 helper for backing up CSV datasets, trained models, and reports.

If USE_AWS_S3 is false or boto3 isn't installed, everything keeps working locally.
Supports explicit keys, IAM roles / default AWS credential chain, and custom
AWS_ENDPOINT_URL (handy for LocalStack or MinIO).
"""

import hashlib
import io
import json
import logging
import os
from typing import Any, Dict, List, Optional

import joblib

try:
    import boto3
    from botocore.exceptions import ClientError, NoCredentialsError
    BOTO3_AVAILABLE = True
except ImportError:
    boto3 = None
    ClientError = Exception
    NoCredentialsError = Exception
    BOTO3_AVAILABLE = False

from config import Config

logger = logging.getLogger(__name__)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class AWSS3Manager:
    """Manages S3 operations for datasets, trained models, and DS reports."""

    def __init__(self):
        self._client = None
        self._bucket = Config.S3_BUCKET_NAME
        self._region = Config.AWS_REGION
        self._initialized = False

    def reset(self):
        """Force re-initialization (useful after env changes or tests)."""
        self._client = None
        self._bucket = Config.S3_BUCKET_NAME
        self._region = Config.AWS_REGION
        self._initialized = False

    @property
    def client(self):
        """Lazy-initialize the boto3 S3 client."""
        if not self._initialized:
            self._initialize_client()
        return self._client

    def _initialize_client(self):
        """Initialize the S3 client with explicit keys, IAM role, or endpoint URL."""
        self._bucket = Config.S3_BUCKET_NAME
        self._region = Config.AWS_REGION
        if not Config.USE_AWS_S3:
            logger.info("AWS S3 disabled - using local file storage only")
            self._client = None
            self._initialized = True
            return

        if not BOTO3_AVAILABLE:
            logger.warning("boto3 is not installed; install boto3 to enable AWS S3 integration")
            self._client = None
            self._initialized = True
            return

        try:
            kwargs: Dict[str, Any] = {"region_name": self._region}
            if Config.AWS_ACCESS_KEY_ID and Config.AWS_SECRET_ACCESS_KEY:
                kwargs["aws_access_key_id"] = Config.AWS_ACCESS_KEY_ID
                kwargs["aws_secret_access_key"] = Config.AWS_SECRET_ACCESS_KEY
                if Config.AWS_SESSION_TOKEN:
                    kwargs["aws_session_token"] = Config.AWS_SESSION_TOKEN
            if Config.AWS_ENDPOINT_URL:
                kwargs["endpoint_url"] = Config.AWS_ENDPOINT_URL
            self._client = boto3.client("s3", **kwargs)
            self._initialized = True
            logger.info("AWS S3 client initialized for bucket: %s", self._bucket)
        except Exception as exc:
            logger.warning("Failed to initialize AWS S3 client: %s", exc)
            self._client = None
            self._initialized = True

    def status(self) -> Dict[str, Any]:
        """Return safe configuration/readiness status (no secrets)."""
        return {
            "enabled": bool(Config.USE_AWS_S3),
            "boto3_installed": BOTO3_AVAILABLE,
            "bucket": Config.S3_BUCKET_NAME,
            "region": Config.AWS_REGION,
            "endpoint_url": Config.AWS_ENDPOINT_URL or "AWS Standard",
            "credentials_mode": (
                "explicit_keys"
                if (Config.AWS_ACCESS_KEY_ID and Config.AWS_SECRET_ACCESS_KEY)
                else "iam_role_or_default_chain"
            ),
            "keys": {
                "market_model": Config.S3_MARKET_MODEL_KEY,
                "band_model": Config.S3_BAND_MODEL_KEY,
                "report": Config.S3_REPORT_KEY,
                "datasets_prefix": Config.S3_DATASETS_PREFIX,
            },
        }

    def upload_fileobj(self, file_obj, key: str, extra_args: Optional[dict] = None) -> bool:
        """Upload a binary file object to S3 bucket."""
        if not self.client:
            return False
        try:
            self.client.upload_fileobj(file_obj, self._bucket, key, ExtraArgs=extra_args or {})
            logger.info("Uploaded to s3://%s/%s", self._bucket, key)
            return True
        except (ClientError, NoCredentialsError, Exception) as exc:
            logger.error("S3 upload error for %s: %s", key, exc)
            return False

    def download_fileobj(self, key: str, file_obj) -> bool:
        """Download an object from S3 into a binary file object."""
        if not self.client:
            return False
        try:
            self.client.download_fileobj(self._bucket, key, file_obj)
            logger.info("Downloaded from s3://%s/%s", self._bucket, key)
            return True
        except (ClientError, NoCredentialsError, Exception) as exc:
            logger.error("S3 download error for %s: %s", key, exc)
            return False

    def upload_file(self, local_path: str, key: str, content_type: Optional[str] = None) -> bool:
        """Upload a local file (e.g., CSV dataset or model pickle) to S3."""
        if not os.path.exists(local_path) or not self.client:
            return False
        extra = {"ContentType": content_type} if content_type else None
        try:
            with open(local_path, "rb") as f:
                return self.upload_fileobj(f, key, extra_args=extra)
        except Exception as exc:
            logger.error("Failed to upload local file %s to %s: %s", local_path, key, exc)
            return False

    def download_file(self, key: str, local_path: str) -> bool:
        """Download an S3 object to a local file path."""
        if not self.client:
            return False
        os.makedirs(os.path.dirname(os.path.abspath(local_path)), exist_ok=True)
        try:
            buf = io.BytesIO()
            if not self.download_fileobj(key, buf):
                return False
            buf.seek(0)
            with open(local_path, "wb") as f:
                f.write(buf.read())
            return True
        except Exception as exc:
            logger.error("Failed to download %s to %s: %s", key, local_path, exc)
            return False

    def upload_model(self, model: Any, key: str, model_name: str = "model") -> bool:
        """Serialize and upload a trained model artifact to S3."""
        if not self.client:
            return False
        buffer = io.BytesIO()
        try:
            joblib.dump(model, buffer)
            buffer.seek(0)
            return self.upload_fileobj(
                buffer,
                key,
                extra_args={"ContentType": "application/octet-stream"},
            )
        except Exception as exc:
            logger.error("Failed to upload model %s: %s", model_name, exc)
            return False

    def download_model(self, key: str) -> Optional[Any]:
        """Download and deserialize a model artifact from S3."""
        if not self.client:
            return None
        try:
            buffer = io.BytesIO()
            if not self.download_fileobj(key, buffer):
                return None
            buffer.seek(0)
            return joblib.load(buffer)
        except Exception as exc:
            logger.error("Failed to load model from %s: %s", key, exc)
            return None

    def upload_report(self, report_data: Dict, key: str) -> bool:
        """Upload a JSON report to S3 as UTF-8 bytes (boto3 requires binary stream)."""
        if not self.client:
            return False
        try:
            payload = json.dumps(report_data, indent=2).encode("utf-8")
            buffer = io.BytesIO(payload)
            return self.upload_fileobj(
                buffer,
                key,
                extra_args={"ContentType": "application/json"},
            )
        except Exception as exc:
            logger.error("Failed to upload report %s: %s", key, exc)
            return False

    def download_report(self, key: str) -> Optional[Dict]:
        """Download and parse a JSON report from S3."""
        if not self.client:
            return None
        try:
            buffer = io.BytesIO()
            if not self.download_fileobj(key, buffer):
                return None
            buffer.seek(0)
            return json.loads(buffer.read().decode("utf-8"))
        except Exception as exc:
            logger.error("Failed to download report from %s: %s", key, exc)
            return None

    def list_objects(self, prefix: str = "") -> List[Dict[str, Any]]:
        """List objects under a prefix in S3."""
        if not self.client:
            return []
        try:
            resp = self.client.list_objects_v2(Bucket=self._bucket, Prefix=prefix)
            return [
                {
                    "key": obj["Key"],
                    "size_bytes": int(obj["Size"]),
                    "last_modified": obj["LastModified"].isoformat(),
                }
                for obj in resp.get("Contents", [])
            ]
        except (ClientError, NoCredentialsError, Exception) as exc:
            logger.error("S3 list error for prefix '%s': %s", prefix, exc)
            return []

    def file_exists(self, key: str) -> bool:
        """Check whether an object exists in S3."""
        if not self.client:
            return False
        try:
            self.client.head_object(Bucket=self._bucket, Key=key)
            return True
        except Exception as exc:
            resp = getattr(exc, "response", {})
            if resp.get("Error", {}).get("Code") == "404":
                return False
            logger.warning("Error checking S3 object existence for %s: %s", key, exc)
            return False


# Global instance for easy import
s3_manager = AWSS3Manager()


def get_s3_status() -> Dict[str, Any]:
    return s3_manager.status()


def upload_model_to_s3(model: Any, key: str = None, model_name: str = "price_model") -> bool:
    target_key = key or Config.S3_MARKET_MODEL_KEY
    return s3_manager.upload_model(model, target_key, model_name=model_name)


def download_model_from_s3(key: str = None) -> Optional[Any]:
    target_key = key or Config.S3_MARKET_MODEL_KEY
    return s3_manager.download_model(target_key)


def upload_report_to_s3(report_data: Dict, key: str = None) -> bool:
    return s3_manager.upload_report(report_data, key or Config.S3_REPORT_KEY)


def download_report_from_s3(key: str = None) -> Optional[Dict]:
    return s3_manager.download_report(key or Config.S3_REPORT_KEY)


def upload_file_to_s3(local_path: str, key: str, content_type: Optional[str] = None) -> bool:
    return s3_manager.upload_file(local_path, key, content_type=content_type)


def sync_artifacts_to_s3() -> Dict[str, Any]:
    """Sync local ML artifacts, DS report, and bundled/imported CSV datasets to S3."""
    if not Config.USE_AWS_S3:
        return {
            "synced": False,
            "reason": "USE_AWS_S3 is false. Set USE_AWS_S3=true and AWS credentials (or IAM role) to sync.",
            "uploaded": [],
            "failed": [],
        }
    if not BOTO3_AVAILABLE:
        return {
            "synced": False,
            "reason": "boto3 is not installed. Run 'pip install boto3' first.",
            "uploaded": [],
            "failed": [],
        }

    targets = [
        (os.path.join(Config.DS_ARTIFACTS_DIR, "best_market_model.pkl"), Config.S3_MARKET_MODEL_KEY, "application/octet-stream"),
        (os.path.join(Config.DS_ARTIFACTS_DIR, "best_band_model.pkl"), Config.S3_BAND_MODEL_KEY, "application/octet-stream"),
        (os.path.join(Config.DS_ARTIFACTS_DIR, "ds_report.json"), Config.S3_REPORT_KEY, "application/json"),
    ]
    if os.path.exists(Config.DATA_CSV_PATH):
        fname = os.path.basename(Config.DATA_CSV_PATH)
        targets.append((Config.DATA_CSV_PATH, f"{Config.S3_DATASETS_PREFIX}{fname}", "text/csv"))

    if os.path.isdir(Config.DATASET_IMPORT_DIR):
        for fname in sorted(os.listdir(Config.DATASET_IMPORT_DIR)):
            if fname.lower().endswith(".csv"):
                fpath = os.path.join(Config.DATASET_IMPORT_DIR, fname)
                targets.append((fpath, f"{Config.S3_DATASETS_PREFIX}imported/{fname}", "text/csv"))

    uploaded: List[Dict[str, Any]] = []
    failed: List[str] = []
    for local_path, key, ctype in targets:
        if not os.path.exists(local_path):
            continue
        if s3_manager.upload_file(local_path, key, content_type=ctype):
            uploaded.append(
                {
                    "key": f"s3://{Config.S3_BUCKET_NAME}/{key}",
                    "bytes": os.path.getsize(local_path),
                    "sha256": _sha256_file(local_path)[:16],
                }
            )
        else:
            failed.append(key)

    return {
        "synced": len(failed) == 0 and len(uploaded) > 0,
        "reason": f"Uploaded {len(uploaded)} artifacts to s3://{Config.S3_BUCKET_NAME}/" if uploaded else "No artifacts uploaded.",
        "uploaded": uploaded,
        "failed": failed,
    }
