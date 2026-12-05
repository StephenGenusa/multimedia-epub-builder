"""End-to-end automated tests for the multi-media EPUB 3 ebook builder."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from build_epub import main as cli_main
from epub_builder.discovery import discover_book, resolve_include_extensions, title_from_filename
from epub_builder.media import probe_audio, probe_image, probe_video
from epub_builder.models import CompressionSettings
from epub_builder.validator import validate_epub


def _run_ffmpeg(cmd: list[str]) -> None:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg fixture failed: {' '.join(cmd)}\n{res.stderr}")


def _generate_test_mp4(
    path: Path,
    width: int = 640,
    height: int = 360,
    duration: float = 1.5,
    with_audio: bool = True,
    crf: int = 18,
    codec: str = "libx264",
    pix_fmt: str = "yuv420p",
) -> Path:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=24:duration={duration}",
    ]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"])
    cmd.extend(["-c:v", codec])
    if codec == "libx264":
        cmd.extend(["-crf", str(crf), "-pix_fmt", pix_fmt])
    if with_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "128k"])
    else:
        cmd.append("-an")
    cmd.extend(["-movflags", "+faststart", str(path)])
    _run_ffmpeg(cmd)
    return path


def _generate_test_audio(path: Path, duration: float = 1.5, freq: int = 440) -> Path:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration={duration}",
    ]
    ext = path.suffix.lower()
    if ext == ".mp3":
        cmd.extend(["-c:a", "libmp3lame", "-b:a", "128k"])
    elif ext == ".m4a":
        cmd.extend(["-c:a", "aac", "-b:a", "128k"])
    cmd.append(str(path))
    _run_ffmpeg(cmd)
    return path


def _generate_test_image(path: Path, width: int = 640, height: int = 480) -> Path:
    _run_ffmpeg([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=1:duration=1",
        "-frames:v", "1", str(path),
    ])
    return path


def _generate_animated_gif(path: Path, width: int = 320, height: int = 240, duration: float = 1.0) -> Path:
    _run_ffmpeg([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=10:duration={duration}",
        "-vf", "split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse",
        str(path),
    ])
    return path


def _generate_animated_webp(path: Path, width: int = 320, height: int = 240, duration: float = 1.0) -> Path:
    _run_ffmpeg([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=10:duration={duration}",
        "-c:v", "libwebp_anim", "-loop", "0", str(path),
    ])
    return path


class TestDiscoveryAndModels(unittest.TestCase):
    def test_title_from_filename(self) -> None:
        self.assertEqual(title_from_filename(Path("01_product-demo.mp4")), "Product Demo")
        self.assertEqual(title_from_filename(Path("10-ui_reel_HD.mp4")), "Ui Reel HD")
        self.assertEqual(title_from_filename(Path("003.mp4")), "003")

    def test_explicit_include_resolution(self) -> None:
        self.assertEqual(resolve_include_extensions("video"), (".mp4",))
        self.assertEqual(resolve_include_extensions("audio"), (".mp3", ".m4a"))
        self.assertEqual(resolve_include_extensions("image"), (".jpg", ".jpeg", ".png", ".gif"))
        self.assertEqual(resolve_include_extensions("text"), (".md", ".txt"))
        with self.assertRaises(ValueError):
            resolve_include_extensions("mixed")
        self.assertEqual(
            resolve_include_extensions("mixed", ["mp4,mp3", "html"]),
            (".mp4", ".mp3", ".html", ".htm", ".xhtml"),
        )

    def test_compression_override_auto_enables(self) -> None:
        default = CompressionSettings.resolve()
        self.assertFalse(default.enabled)
        custom = CompressionSettings.resolve(preset="none", crf=26)
        self.assertTrue(custom.enabled)
        self.assertEqual(custom.preset, "balanced")
        self.assertEqual(custom.crf, 26)

    def test_explicit_opt_in_isolation_and_book_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "1_video.mp4").write_bytes(b"v")
            (root / "2_track.mp3").write_bytes(b"a")
            (root / "3_photo.jpg").write_bytes(b"i")
            (root / "4_chapter.md").write_text("# Hello", encoding="utf-8")

            # Default (--type video) must ONLY pick up .mp4
            cfg_v = discover_book(root)
            self.assertEqual([i.source_path.name for i in cfg_v.items], ["1_video.mp4"])
            self.assertEqual(cfg_v.toc_style, "grid")

            # --type audio must ONLY pick up .mp3/.m4a
            cfg_a = discover_book(root, book_type="audio")
            self.assertEqual([i.source_path.name for i in cfg_a.items], ["2_track.mp3"])
            self.assertEqual(cfg_a.toc_style, "list")

            # --type text must ONLY pick up .md/.txt
            cfg_t = discover_book(root, book_type="text")
            self.assertEqual([i.source_path.name for i in cfg_t.items], ["4_chapter.md"])
            self.assertEqual(cfg_t.toc_style, "text")

            # book.yaml metadata override
            (root / "book.yaml").write_text(
                "title: Generic Ebook\nauthor: Alex\ntype: mixed\ninclude: [mp4, mp3]\n",
                encoding="utf-8",
            )
            cfg_m = discover_book(root)
            self.assertEqual(cfg_m.title, "Generic Ebook")
            self.assertEqual(cfg_m.author, "Alex")
            self.assertEqual([i.source_path.name for i in cfg_m.items], ["1_video.mp4", "2_track.mp3"])


class TestVideoPipeline(unittest.TestCase):
    def test_default_video_build_toc_styles_and_target_auto_conversion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vdir = root / "videos"
            vdir.mkdir()
            h264_src = _generate_test_mp4(vdir / "01_alpha & beta.mp4", 640, 360, duration=1.5)
            _generate_test_mp4(
                vdir / "02_mpeg4_odd.mp4", 641, 361, duration=0.6, with_audio=False, codec="mpeg4"
            )
            (vdir / "01_alpha & beta.txt").write_text("XML <ok> & quotes.", encoding="utf-8")

            out_epub = root / "out.epub"
            cache_dir = root / "cache"
            rc = cli_main([str(vdir), "-o", str(out_epub), "--cache-dir", str(cache_dir)])
            self.assertEqual(rc, 0)
            report = validate_epub(out_epub)
            self.assertTrue(report.ok, f"Validation errors: {report.errors}")
            self.assertEqual(report.video_count, 2)

            extract_dir = root / "ex"
            extract_dir.mkdir()
            with zipfile.ZipFile(out_epub, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("OEBPS/styles/book.css", names)
                self.assertIn("OEBPS/posters/cover.png", names)
                self.assertIn("OEBPS/contents.xhtml", names)
                css = zf.read("OEBPS/styles/book.css").decode("utf-8")
                self.assertNotIn("vh", css)
                self.assertNotIn("display: flex", css)
                # Video 1 (already H.264) passed through; Video 2 (mpeg4 odd) auto-converted for apple target
                v1 = Path(zf.extract("OEBPS/videos/item_001.mp4", extract_dir))
                v2 = Path(zf.extract("OEBPS/videos/item_002.mp4", extract_dir))
                self.assertEqual(v1.stat().st_size, h264_src.stat().st_size)
                p2 = probe_video(v2)
                self.assertEqual(p2.video_codec, "h264")
                self.assertEqual(p2.pix_fmt, "yuv420p")
                self.assertEqual(p2.width % 2, 0)
                self.assertEqual(p2.height % 2, 0)

    def test_subtitles_sections_about_contact_auto_theme_and_multi_volume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vdir = root / "src"
            sec1 = vdir / "01_part_one"
            sec2 = vdir / "02_part_two"
            sec1.mkdir(parents=True)
            sec2.mkdir(parents=True)

            _generate_test_mp4(sec1 / "01_opener.mp4", 1280, 720, duration=1.5, crf=12)
            _generate_test_mp4(sec2 / "01_closer.mp4", 1280, 720, duration=1.5, crf=12)
            (sec1 / "01_opener.srt").write_text(
                "1\n00:00:00,000 --> 00:00:01,000\nHello captions.\n", encoding="utf-8"
            )
            (vdir / "about.md").write_text("# About\n\nBuilt with **epub_builder**.", encoding="utf-8")
            (vdir / "contact.md").write_text("mailto:test@example.com", encoding="utf-8")

            out_epub = root / "series.epub"
            cache_dir = root / "cache"
            rc = cli_main([
                str(vdir), "-o", str(out_epub),
                "--recursive", "--theme", "auto",
                "--subject", "Design,Film", "--rights", "© 2026 Test",
                "--max-epub-mb", "3.0",
                "--cache-dir", str(cache_dir),
            ])
            self.assertEqual(rc, 0)
            vol1 = root / "series_vol1.epub"
            vol2 = root / "series_vol2.epub"
            self.assertTrue(vol1.is_file() and vol2.is_file())
            self.assertTrue(validate_epub(vol1).ok)
            self.assertTrue(validate_epub(vol2).ok)

            with zipfile.ZipFile(vol1, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("OEBPS/subtitles/item_001_1_en.vtt", names)
                self.assertIn("OEBPS/about.xhtml", names)
                self.assertIn("OEBPS/contact.xhtml", names)
                css = zf.read("OEBPS/styles/book.css").decode("utf-8")
                self.assertIn("prefers-color-scheme: dark", css)
                opf = zf.read("OEBPS/content.opf").decode("utf-8")
                self.assertIn("belongs-to-collection", opf)
                self.assertIn("<dc:subject>Design</dc:subject>", opf)
                self.assertIn("captions", opf)


class TestAudiobookPipeline(unittest.TestCase):
    def test_audiobook_with_wav_auto_conversion_smil_and_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            adir = root / "audiobook"
            adir.mkdir()
            _generate_test_audio(adir / "01_chapter_one.mp3", duration=1.5, freq=440)
            _generate_test_audio(adir / "02_chapter_two.wav", duration=1.2, freq=520)
            (adir / "01_chapter_one.md").write_text("Companion **transcript** for chapter one.", encoding="utf-8")

            out_epub = root / "audiobook.epub"
            cache_dir = root / "cache"
            rc = cli_main([
                str(adir), "-o", str(out_epub),
                "--type", "audio",
                "--include", "mp3,wav",
                "--target", "apple,android",
                "--cache-dir", str(cache_dir),
            ])
            self.assertEqual(rc, 0)
            report = validate_epub(out_epub)
            self.assertTrue(report.ok, f"Validation errors: {report.errors}")
            self.assertEqual(report.audio_count, 2)
            # SMIL is ON by default for audio
            self.assertEqual(report.smil_count, 2)

            extract_dir = root / "ex"
            extract_dir.mkdir()
            with zipfile.ZipFile(out_epub, "r") as zf:
                names = set(zf.namelist())
                # .wav converted to .mp3 for universal/android target, stored ZIP_STORED
                self.assertIn("OEBPS/audio/item_001.mp3", names)
                self.assertIn("OEBPS/audio/item_002.mp3", names)
                self.assertIn("OEBPS/smil/item_001.smil", names)
                self.assertIn("OEBPS/smil/item_002.smil", names)
                for info in zf.infolist():
                    if info.filename.endswith(".mp3"):
                        self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                opf = zf.read("OEBPS/content.opf").decode("utf-8")
                self.assertIn('media-overlay="smil-001"', opf)
                self.assertIn('property="media:duration"', opf)
                self.assertIn("synchronizedAudioText", opf)
                p1 = zf.read("OEBPS/pages/item_001.xhtml").decode("utf-8")
                self.assertIn("<audio src=\"../audio/item_001.mp3\"", p1)
                self.assertIn("<strong>transcript</strong>", p1)
                a2 = Path(zf.extract("OEBPS/audio/item_002.mp3", extract_dir))
                p_a2 = probe_audio(a2)
                self.assertEqual(p_a2.audio_codec, "mp3")
                self.assertEqual(p_a2.sample_rate, 44100)


class TestImageGifAndWebPPipeline(unittest.TestCase):
    def test_animated_gif_preserved_apple_5_6mp_cap_and_android_webp_conversion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            idir = root / "art"
            idir.mkdir()
            # 1) Normal JPG
            _generate_test_image(idir / "01_photo.jpg", 800, 600)
            # 2) Oversized 4000x3000 PNG (12 MP > Apple 5.6 MP cap & > Android 3200px edge cap)
            _generate_test_image(idir / "02_huge.png", 4000, 3000)
            # 3) Animated GIF (must remain intact as animated GIF, never split into frames!)
            _generate_animated_gif(idir / "03_loop.gif", 320, 240, duration=0.8)
            # 4) Static WebP (allowed on Apple, auto-converted to JPG/PNG on Android)
            _generate_test_image(idir / "04_static.webp", 640, 480)
            # 5) Animated WebP (auto-converted to looping H.264 MP4)
            _generate_animated_webp(idir / "05_anim.webp", 320, 240, duration=0.8)

            cache_dir = root / "cache"

            # Build for --target apple
            out_apple = root / "apple_art.epub"
            rc_a = cli_main([
                str(idir), "-o", str(out_apple),
                "--type", "image", "--include", "jpg,png,gif,webp",
                "--target", "apple",
                "--cache-dir", str(cache_dir),
            ])
            self.assertEqual(rc_a, 0)
            rep_a = validate_epub(out_apple)
            self.assertTrue(rep_a.ok, f"Apple validation errors: {rep_a.errors}")
            # 4 images + 1 animated WebP converted to looping MP4 video
            self.assertEqual(rep_a.image_count, 4)
            self.assertEqual(rep_a.video_count, 1)

            ex_a = root / "ex_a"
            ex_a.mkdir()
            with zipfile.ZipFile(out_apple, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("OEBPS/images/item_003.gif", names)
                self.assertIn("OEBPS/images/item_004.webp", names)
                self.assertIn("OEBPS/videos/item_005.mp4", names)
                # Verify oversized PNG was downscaled <= 5.6 MP
                img2_name = next(n for n in names if n.startswith("OEBPS/images/item_002."))
                img2 = Path(zf.extract(img2_name, ex_a))
                p2 = probe_image(img2)
                self.assertLessEqual(p2.width * p2.height, 5_600_000)
                # Verify animated GIF still has multiple frames (never broken into frames!)
                gif3 = Path(zf.extract("OEBPS/images/item_003.gif", ex_a))
                self.assertGreater(probe_image(gif3).frame_count, 1)
                # Verify animated WebP became a looping H.264 MP4
                p5_xhtml = zf.read("OEBPS/pages/item_005.xhtml").decode("utf-8")
                self.assertIn('loop="loop"', p5_xhtml)

            # Build for --target android --animated-as-video
            out_android = root / "android_art.epub"
            rc_an = cli_main([
                str(idir), "-o", str(out_android),
                "--type", "image", "--include", "jpg,png,gif,webp",
                "--target", "android", "--animated-as-video",
                "--cache-dir", str(cache_dir),
            ])
            self.assertEqual(rc_an, 0)
            rep_an = validate_epub(out_android)
            self.assertTrue(rep_an.ok, f"Android validation errors: {rep_an.errors}")
            # Both animated GIF and animated WebP converted to looping MP4 -> 2 videos, 3 images
            self.assertEqual(rep_an.video_count, 2)
            self.assertEqual(rep_an.image_count, 3)

            with zipfile.ZipFile(out_android, "r") as zf:
                names = set(zf.namelist())
                # Static WebP auto-converted to JPG/PNG for Android
                self.assertNotIn("OEBPS/images/item_004.webp", names)
                self.assertTrue(
                    "OEBPS/images/item_004.jpg" in names or "OEBPS/images/item_004.png" in names
                )


class TestTextHtmlAndMixedPipeline(unittest.TestCase):
    def test_text_html_chapter_normalization_with_local_images_and_mixed_book(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mdir = root / "mixed_book"
            figs = mdir / "figs"
            figs.mkdir(parents=True)

            _generate_test_image(figs / "diagram.webp", 640, 360)
            _generate_test_mp4(mdir / "01_intro.mp4", 640, 360, duration=1.0)
            (mdir / "02_notes.md").write_text(
                "# Chapter Two\n\n> A blockquote.\n\n1. First\n2. Second\n\n```python\nx = 1 & 2\n```\n",
                encoding="utf-8",
            )
            # Raw HTML5 with unclosed void tags (<br>, <hr>, <img>), <script>, and local WebP img
            (mdir / "03_article.html").write_text(
                "<!DOCTYPE html><html><head><title>HTML Chapter</title>"
                "<script>alert('strip me');</script></head>"
                "<body><h1>HTML & Friends</h1><p>Line one<br>Line two</p><hr>"
                "<img src='figs/diagram.webp' alt='Chart'></body></html>",
                encoding="utf-8",
            )

            out_epub = root / "mixed.epub"
            cache_dir = root / "cache"
            rc = cli_main([
                str(mdir), "-o", str(out_epub),
                "--type", "mixed",
                "--include", "mp4,md,html",
                "--target", "universal",
                "--cache-dir", str(cache_dir),
            ])
            self.assertEqual(rc, 0)
            rep = validate_epub(out_epub)
            self.assertTrue(rep.ok, f"Mixed book validation errors: {rep.errors}")
            self.assertEqual(rep.video_count, 1)

            with zipfile.ZipFile(out_epub, "r") as zf:
                names = set(zf.namelist())
                p2 = zf.read("OEBPS/pages/item_002.xhtml").decode("utf-8")
                self.assertIn("<blockquote>", p2)
                self.assertIn("<ol>", p2)
                self.assertRegex(p2, r"<pre><code[^>]*>x = 1 &amp; 2\n</code></pre>")

                p3 = zf.read("OEBPS/pages/item_003.xhtml").decode("utf-8")
                self.assertNotIn("<script", p3)
                self.assertIn("<br />", p3)
                self.assertIn("<hr />", p3)
                # Local WebP img inside HTML was converted to JPG/PNG for universal target and bundled!
                bundled = [n for n in names if n.startswith("OEBPS/assets/item_003_img_01.")]
                self.assertEqual(len(bundled), 1)
                self.assertFalse(bundled[0].endswith(".webp"))


if __name__ == "__main__":
    unittest.main()
