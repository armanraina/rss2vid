import io

from PIL import Image, ImageOps, UnidentifiedImageError

from .models import file_hash, identifier


def save_image(directory, data: bytes, portrait: bool = False) -> str:
    if len(data) > 10 * 1024 * 1024:
        raise ValueError("Artwork exceeds 10 MiB")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in ("PNG", "JPEG") or image.width * image.height > 16_000_000:
                raise ValueError("Artwork must be PNG/JPEG at most 16 megapixels")
            image.load()
            directory.mkdir(parents=True, exist_ok=True)
            temporary = directory / f"{identifier()}.png"
            normalized = ImageOps.exif_transpose(image).convert("RGB") if portrait else image.convert("RGB")
            if portrait:
                normalized.thumbnail((1600, 1600))
            normalized.save(temporary)
            name = file_hash(temporary) + ".png"
            destination = directory / name
            try:
                if not destination.is_file() or file_hash(destination) + ".png" != name:
                    temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)
            return name
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as error:
        raise ValueError("Artwork is not a valid bounded PNG/JPEG") from error
