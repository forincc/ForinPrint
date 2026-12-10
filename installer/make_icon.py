"""生成多尺寸 Windows 图标 installer/ForinPrint.ico"""
from pathlib import Path
from PIL import Image, ImageDraw


def draw_icon(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = max(2, size // 32)
    draw.rounded_rectangle(
        (pad, pad, size - pad, size - pad),
        radius=size // 4,
        fill=(37, 99, 235, 255),
    )
    draw.rectangle(
        (size * 0.30, size * 0.20, size * 0.70, size * 0.38),
        fill=(219, 234, 254, 255),
    )
    draw.rounded_rectangle(
        (size * 0.17, size * 0.34, size * 0.83, size * 0.65),
        radius=max(3, size // 18),
        fill=(255, 255, 255, 255),
    )
    stroke = max(2, size // 36)
    draw.rounded_rectangle(
        (size * 0.30, size * 0.52, size * 0.70, size * 0.80),
        radius=max(2, size // 42),
        fill=(239, 246, 255, 255),
        outline=(37, 99, 235, 255),
        width=stroke,
    )
    draw.ellipse(
        (size * 0.67, size * 0.42, size * 0.75, size * 0.50),
        fill=(34, 197, 94, 255),
    )
    line_w = max(2, size // 36)
    draw.line(
        (size * 0.38, size * 0.63, size * 0.62, size * 0.63),
        fill=(37, 99, 235, 255),
        width=line_w,
    )
    draw.line(
        (size * 0.38, size * 0.71, size * 0.56, size * 0.71),
        fill=(96, 165, 250, 255),
        width=line_w,
    )
    return img


def main() -> None:
    out_path = Path(__file__).resolve().parent / "ForinPrint.ico"
    base = draw_icon(256)
    base.save(
        out_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Generated icon: {out_path}")


if __name__ == "__main__":
    main()
