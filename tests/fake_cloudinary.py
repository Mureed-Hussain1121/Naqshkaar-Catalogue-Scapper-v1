"""A scriptable stand-in for Cloudinary: no network, deterministic results."""

from cloudinary import exceptions as cx

from catalogue.images.cloudinary_service import CloudinaryService


class FakeCloudinary:
    """Pass `fake.upload` / `fake.destroy` to CloudinaryService.

    fail   {substring of source url: exception | [exceptions]}  A list is used up one per call
           (a temporary problem that clears); a single exception is raised every time.
    """

    def __init__(self, fail=None):
        self.fail = fail or {}
        self.assets: dict[str, dict] = {}  # public_id -> response
        self.calls: list[dict] = []
        self.deleted: list[str] = []

    def upload(self, source_url, **options):
        self.calls.append({"url": source_url, **options})
        for needle, problem in self.fail.items():
            if needle in source_url:
                if isinstance(problem, list):
                    if problem:
                        raise problem.pop(0)
                else:
                    raise problem
        public_id = options["public_id"]
        if public_id in self.assets and not options.get("overwrite"):
            return self.assets[
                public_id
            ]  # exactly what Cloudinary does: returns the existing asset
        response = {
            "public_id": public_id,
            "secure_url": f"https://res.cloudinary.com/demo/image/upload/v1/{public_id}.jpg",
            "width": 800,
            "height": 600,
        }
        self.assets[public_id] = response
        return response

    def destroy(self, public_id, **options):
        self.deleted.append(public_id)
        return {"result": "ok" if self.assets.pop(public_id, None) else "not found"}


def make_service(fake: FakeCloudinary, **kwargs) -> CloudinaryService:
    kwargs.setdefault("sleep", lambda seconds: None)
    return CloudinaryService(
        cloud_name="demo", api_key="key", api_secret="secret",
        uploader=fake.upload, destroyer=fake.destroy, **kwargs,
    )  # fmt: skip


BAD_REQUEST = cx.BadRequest("Invalid image file")
UNAUTHORIZED = cx.AuthorizationRequired("Invalid api_key")
