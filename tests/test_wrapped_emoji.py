from collections import Counter
from datetime import datetime
from io import BytesIO
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image

from utils.wordcloud import BUDAPEST
from utils.wrapped import Sample, WrappedStats
from utils.wrapped_cards import render_cards
from utils.wrapped_emoji import (
    asset_still, collect_asset_frames, custom_url, emoji_rankings,
    sticker_rankings, sticker_url, unicode_still, COLOR_FONT,
)
from utils.wrapped_checkpoint import encode, decode


def demo_stats():
    now = datetime(2026, 12, 24, tzinfo=BUDAPEST)
    stats = WrappedStats(2026, now)
    when = datetime(2026, 6, 1, tzinfo=BUDAPEST)
    stats.add(Sample(
        1, 2, 3, when,
        "<:OMEGALUL:11> <:omegalul~1:12> <a:omegalul:13> 😹",
        reactions=(("<:keKW:14>", 3), ("<:KEKW~2:15>", 2), ("❤️", 1)),
        stickers=(("wave", 16, 1), ("wave", 17, 4), ("lottie", 18, 3)),
    ))
    stats.add(Sample(2, 2, 3, when, "<:OMEGALUL:11> 😹",
                     stickers=(("wave", 16, 1),)))
    return stats


class MemeRankingsTests(unittest.TestCase):
    def test_names_are_casefolded_and_duplicate_suffix_is_removed(self):
        stats = demo_stats()
        self.assertEqual(emoji_rankings(stats.emojis)[0],
                         ("<:OMEGALUL:11>", 4,
                          ("<:OMEGALUL:11>", "<:omegalul~1:12>", "<a:omegalul:13>")))
        self.assertEqual(emoji_rankings(stats.reaction_emojis)[0],
                         ("<:keKW:14>", 5, ("<:keKW:14>", "<:KEKW~2:15>")))
        self.assertEqual(emoji_rankings(Counter({"<::": 2, "😂": 1}))[0][1], 2)
        self.assertEqual(sticker_rankings(stats)[0], ("wave", 3, ((16, 1), (17, 4))))
        saved = decode(encode(vars(stats)))
        self.assertEqual(saved["sticker_variants"], stats.sticker_variants)

    def test_urls_use_discord_endpoint_and_real_ids_only(self):
        self.assertEqual(custom_url("<a:omegalul~1:12>"), "https://cdn.discordapp.com/emojis/12.gif?size=128")
        self.assertEqual(sticker_url((16, 1)), "https://cdn.discordapp.com/stickers/16.png")
        self.assertEqual(sticker_url((16, 2)), "https://cdn.discordapp.com/stickers/16.png")
        self.assertEqual(sticker_url((16, 4)), "https://media.discordapp.net/stickers/16.gif")
        self.assertIsNone(custom_url("<:foo:0>"))
        self.assertIsNone(sticker_url(("evil.com/1", 1)))
        self.assertIsNone(sticker_url((16, 3)))  # JSON/Lottie is label fallback

    def test_first_frame_and_alpha(self):
        buffer = BytesIO()
        Image.new("RGBA", (30, 30), (255, 0, 0, 128)).save(buffer, "PNG")
        frame = asset_still(buffer.getvalue())
        self.assertEqual(frame.getpixel((1, 1)), (255, 0, 0, 128))
        self.assertIsNone(asset_still(b"not an image"))
        huge = BytesIO()
        Image.new("RGBA", (1500, 1500)).save(huge, "PNG")
        self.assertIsNone(asset_still(huge.getvalue()))

    @unittest.skipUnless(COLOR_FONT.exists(), "Local Noto color font unavailable")
    def test_unicode_actual_colour_sprite(self):
        frame = unicode_still("😹")
        self.assertIsNotNone(frame)
        self.assertTrue(any(r != b and a for r, g, b, a in frame.getdata()))
        self.assertIsNone(unicode_still("\U0010ffff"))

    def test_card_embeds_images(self):
        stats = demo_stats()
        frames = {("emoji", "<:OMEGALUL:11>"): Image.new("RGBA", (50, 50), "#FF0000"),
                  ("reaction", "<:keKW:14>"): Image.new("RGBA", (50, 50), "#00FF00"),
                  ("sticker", "wave"): Image.new("RGBA", (50, 50), "#0000FF")}
        cards = render_cards(stats, 1, 1, {3:"test"}, {2:"member"}, asset_frames=frames)
        with Image.open(cards[4]) as card:
            self.assertEqual(card.getpixel((110, 402)), (255, 0, 0))
            self.assertEqual(card.getpixel((110, 570)), (0, 255, 0))
            self.assertEqual(card.getpixel((110, 738)), (0, 0, 255))


class AssetCollectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_leader_falls_back_to_real_variant(self):
        stats = demo_stats()
        fake_frame = Image.new("RGBA", (20, 20), "#FF0000")
        async def mock_download(session, url):
            return fake_frame if url and ("/12." in url or "/17." in url) else None
        with patch("utils.wrapped_emoji.download_asset", new=AsyncMock(side_effect=mock_download)) as download:
            frames = await collect_asset_frames(stats)
        self.assertIs(frames[("emoji", "<:OMEGALUL:11>")], fake_frame)
        self.assertIs(frames[("sticker", "wave")], fake_frame)
        self.assertNotIn(("reaction", "<:keKW:14>"), frames)
        urls = [call.args[1] for call in download.await_args_list]
        self.assertIn("https://cdn.discordapp.com/emojis/11.png?size=128", urls)
        self.assertIn("https://cdn.discordapp.com/stickers/16.png", urls)
        self.assertNotIn("https://cdn.discordapp.com/stickers/18.json", urls)


if __name__ == "__main__":
    unittest.main()
