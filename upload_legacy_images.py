import os
import json
from pathlib import Path
from dotenv import load_dotenv
import cloudinary
import cloudinary.uploader

load_dotenv()

cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True
)

if not all([
    os.getenv("CLOUDINARY_CLOUD_NAME"),
    os.getenv("CLOUDINARY_API_KEY"),
    os.getenv("CLOUDINARY_API_SECRET")
]):
    raise RuntimeError("Cloudinary credentials are missing.")

base = Path("static/uploads/products")

images = {
    4: "15d76e5973464e06985bd187d86491e6_milk.png",
    5: "86776d4aad61466e89f5f8adfd11cc2e_buttermilk.png",
    6: "e3375141a4ec46c6ac99a0920de8aabf_gulab_jamun.png",
    7: "f5196a0440cd440a9f07be85b0e97991_buttermilk.png",
    8: "4ce7a6bc455740f585296b906d098d70_buttermilk.png",
    9: "197b028081774be6814f73f21d8362b8_butter_milk_packet.png",
}

results = {}

for product_id, filename in images.items():
    path = base / filename

    if not path.is_file() or path.stat().st_size == 0:
        raise FileNotFoundError(f"Missing or empty image: {path}")

    print(f"Uploading product ID {product_id}: {filename}")

    uploaded = cloudinary.uploader.upload(
        str(path),
        folder="kiyara/products",
        public_id=f"legacy_migration_product_{product_id}",
        overwrite=True,
        resource_type="image"
    )

    results[str(product_id)] = uploaded["secure_url"]
    print(f"SUCCESS: Product {product_id}")

Path("legacy_cloudinary_urls.json").write_text(
    json.dumps(results, indent=2),
    encoding="utf-8"
)

print("\nAll six uploads completed.")
print("URL mapping saved to legacy_cloudinary_urls.json")
print(json.dumps(results, indent=2))
