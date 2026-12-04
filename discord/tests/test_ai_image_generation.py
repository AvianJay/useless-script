import base64
import io
import json
import sys
import unittest
from contextlib import ExitStack
from email.parser import BytesParser
from email.policy import default
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

import aiohttp
import httpx
from openai import OpenAI
from PIL import Image


DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

import ai_provider
from ai import AICommands


IMAGE_URL = "https://cdn.discordapp.com/attachments/1/2/reference.png"
SECOND_IMAGE_URL = "https://media.discordapp.net/attachments/1/3/style.png"


def image_bytes(image_format="PNG", color=(20, 40, 60)):
    output = io.BytesIO()
    Image.new("RGB", (8, 6), color).save(output, format=image_format)
    return output.getvalue()


def animated_gif_bytes():
    output = io.BytesIO()
    frames = [Image.new("RGB", (8, 6), color) for color in ("red", "blue")]
    frames[0].save(output, format="GIF", save_all=True, append_images=frames[1:], duration=120, loop=0)
    return output.getvalue()


class AIImageInputConfigTests(unittest.TestCase):
    def setUp(self):
        self.store = {
            ai_provider.AI_IMAGE_MODELS_CONFIG_KEY: {
                "gpt-image-2": 250.0,
                "another-image-model": 100.0,
            }
        }
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(
            ai_provider, "get_global_config",
            side_effect=lambda key, default=None: self.store.get(key, default),
        ))
        self.stack.enter_context(patch.object(
            ai_provider, "set_global_config",
            side_effect=lambda key, value: self.store.__setitem__(key, value),
        ))

    def test_default_image_input_tags_are_limited_to_configured_models(self):
        self.assertEqual(ai_provider.get_ai_image_input_models(), ["gpt-image-2"])

    def test_new_configs_include_gpt_image_26_models_with_image_input(self):
        self.store.clear()
        rates = ai_provider.get_ai_image_model_rates()
        for model in ai_provider.AI_GIF_IMAGE_MODELS:
            self.assertEqual(rates[model], 250.0)
            self.assertIn(model, ai_provider.get_ai_image_input_models())

    def test_existing_image_model_rates_and_input_tags_are_preserved(self):
        self.store[ai_provider.AI_IMAGE_INPUT_MODELS_CONFIG_KEY] = []
        ai_provider.ensure_ai_global_config_defaults()
        self.assertEqual(set(ai_provider.get_ai_image_model_rates()), {"gpt-image-2", "another-image-model"})
        self.assertEqual(ai_provider.get_ai_image_input_models(), [])

    def test_tags_filter_unknown_models_and_duplicates(self):
        ai_provider.set_ai_image_input_models([
            "another-image-model", "unknown", "another-image-model",
        ])
        self.assertEqual(ai_provider.get_ai_image_input_models(), ["another-image-model"])

    def test_empty_and_malformed_tags_do_not_enable_image_input(self):
        for value in ([], {"gpt-image-2": True}, "gpt-image-2", None):
            with self.subTest(value=value):
                self.store[ai_provider.AI_IMAGE_INPUT_MODELS_CONFIG_KEY] = value
                self.assertEqual(ai_provider.get_ai_image_input_models(), [])

    def test_removing_then_readding_a_model_does_not_restore_its_tag(self):
        ai_provider.set_ai_image_input_models(["gpt-image-2", "another-image-model"])
        ai_provider.set_ai_image_model_rates({"another-image-model": 100.0})
        self.assertEqual(ai_provider.get_ai_image_input_models(), ["another-image-model"])
        ai_provider.set_ai_image_model_rates({"gpt-image-2": 250.0, "another-image-model": 100.0})
        self.assertEqual(ai_provider.get_ai_image_input_models(), ["another-image-model"])

    def test_changing_prices_preserves_tags_and_new_models_start_without_a_tag(self):
        ai_provider.set_ai_image_model_rates({
            "gpt-image-2": 300.0, "another-image-model": 100.0, "new-model": 50.0,
        })
        self.assertEqual(ai_provider.get_ai_image_input_models(), ["gpt-image-2"])

    def test_display_marks_image_input_and_uses_per_image_rates(self):
        display = ai_provider.format_ai_image_models_for_display(
            ai_provider.get_ai_image_model_rates(), ai_provider.get_ai_image_input_models(),
        )
        self.assertIn("gpt-image-2: 250.00/image [image-input]", display)
        self.assertIn("another-image-model: 100.00/image\n", display + "\n")


class AIImageGenerationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = AICommands(SimpleNamespace())
        self.context = {"user": SimpleNamespace(id=1)}
        self.png = image_bytes()
        self.response = SimpleNamespace(data=[{
            "b64_json": base64.b64encode(self.png).decode("ascii"),
        }])
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.rates = self.stack.enter_context(patch("ai._get_ai_image_model_rates", return_value={
            "gpt-image-2": 250.0, "another-image-model": 100.0,
        }))
        self.stack.enter_context(patch("ai._get_ai_image_model", return_value="gpt-image-2"))
        self.input_models = self.stack.enter_context(patch(
            "ai._get_ai_image_input_models", return_value=["gpt-image-2"],
        ))
        self.fetch = self.stack.enter_context(patch.object(
            self.cog, "_fetch_discord_image_bytes", AsyncMock(return_value=(self.png, None)),
        ))
        self.request = self.stack.enter_context(patch.object(
            self.cog, "_create_image_generation_response", AsyncMock(return_value=self.response),
        ))
        self.stack.enter_context(patch.object(
            self.cog, "_resolve_ai_billing_target", AsyncMock(return_value={
                "payer_id": 1, "payer_user": None, "display_name": "requester",
            }),
        ))
        self.stack.enter_context(patch.object(self.cog, "_get_global_balance", return_value=1000.0))
        self.charge = self.stack.enter_context(patch.object(
            self.cog, "_charge_global_balance",
            side_effect=lambda _payer, amount: (amount, 1000.0 - amount),
        ))
        self.refund = self.stack.enter_context(patch.object(
            self.cog, "_refund_global_balance", return_value=1000.0,
        ))
        self.stack.enter_context(patch.object(self.cog, "_log_economy_transaction"))
        self.stack.enter_context(patch.object(self.cog, "_queue_economy_audit_log"))

    async def test_text_only_generation_sends_no_image(self):
        result = await self.cog._tool_generate_image({"prompt": "Draw a cat"}, self.context)
        self.assertFalse(result["used_reference_image"])
        self.assertEqual(result["reference_image_count"], 0)
        self.assertNotIn("image", self.request.await_args.kwargs)
        self.fetch.assert_not_awaited()
        self.charge.assert_called_once_with(1, 250.0)
        self.refund.assert_not_called()
        self.assertNotIn("output_format", self.request.await_args.kwargs)
        self.assertNotIn("extra_body", self.request.await_args.kwargs)

    async def test_seedream_requests_inline_image_bytes_and_defaults_to_2k(self):
        model = "seedream-5.5-uncensored"
        self.rates.return_value[model] = 100.0
        for size_arg in ({}, {"size": "2k"}):
            with self.subTest(size_arg=size_arg):
                self.context.pop("pending_image_attachments", None)
                result = await self.cog._tool_generate_image({
                    "model": model, "prompt": "Draw a cat", **size_arg,
                }, self.context)
                self.assertEqual(result["size"], "2K")
                self.assertEqual(result["delivered_count"], 1)
                self.assertEqual(self.request.await_args.kwargs, {
                    "model": model, "prompt": "Draw a cat", "n": 1, "size": "2K",
                    "extra_body": {"response_format": "b64_json"},
                })
                self.assertEqual(self.context["pending_image_attachments"][0]["content"], self.png)
        self.refund.assert_not_called()

    async def test_2k_does_not_change_other_models_size_validation(self):
        result = await self.cog._tool_generate_image({"prompt": "Draw a cat", "size": "2K"}, self.context)
        self.assertIn("unsupported image size", result["error"])
        self.request.assert_not_awaited()
        self.charge.assert_not_called()

    async def test_inline_base64_is_delivered_even_if_item_also_has_a_url(self):
        self.response.data[0]["url"] = "https://images.example.test/generated.png"
        result = await self.cog._tool_generate_image({"prompt": "Draw a cat"}, self.context)
        self.assertEqual(result["delivered_count"], 1)
        self.assertEqual(self.context["pending_image_attachments"][0]["content"], self.png)
        self.refund.assert_not_called()

    async def test_inline_image_data_url_is_delivered_as_an_attachment(self):
        encoded = base64.b64encode(self.png).decode("ascii")
        self.response.data = [{"url": f"data:image/png;base64,{encoded}"}]
        result = await self.cog._tool_generate_image({"prompt": "Draw a cat"}, self.context)
        self.assertEqual(result["delivered_count"], 1)
        self.assertEqual(self.context["pending_image_attachments"][0]["content"], self.png)
        self.refund.assert_not_called()

    async def test_external_url_only_is_refunded_without_returning_url(self):
        self.response.data = [{"url": "https://images.example.test/generated.png?signature=private"}]
        result = await self.cog._tool_generate_image({"prompt": "Draw a cat"}, self.context)
        self.assertIn("URL-only", result["error"])
        self.assertNotIn("signature", result["error"])
        self.assertFalse(self.context.get("pending_image_attachments"))
        self.refund.assert_called_once_with(1, 250.0)

    def _enable_gif_models(self):
        self.rates.return_value.update({model: 250.0 for model in ai_provider.AI_GIF_IMAGE_MODELS})
        self.input_models.return_value = ["gpt-image-2", *ai_provider.AI_GIF_IMAGE_MODELS]
        self.response.data = [{"b64_json": base64.b64encode(animated_gif_bytes()).decode("ascii")}]

    async def test_gif_generation_preserves_frames_timing_and_attachment_bytes(self):
        self._enable_gif_models()
        result = await self.cog._tool_generate_image({
            "prompt": "A blinking light, seamless loop", "output_format": "gif",
            "frame_count": 2, "frame_duration_ms": 120,
        }, self.context)
        self.assertEqual(result["model"], "gpt-image-2.6")
        self.assertEqual(result["output_format"], "gif")
        self.assertEqual(result["frame_count"], 2)
        self.assertEqual(result["frame_duration_ms"], 120)
        self.assertEqual(result["size"], "auto")
        self.request.assert_awaited_once_with(
            model="gpt-image-2.6", prompt="A blinking light, seamless loop", n=1, size="auto",
            output_format="gif", extra_body={"frame_count": 2, "frame_duration_ms": 120},
        )
        [payload] = self.context["pending_image_attachments"]
        self.assertTrue(payload["filename"].endswith(".gif"))
        self.assertEqual(payload["content"], animated_gif_bytes())
        [attachment] = self.cog._build_pending_image_files([payload])
        try:
            self.assertEqual(attachment.filename, payload["filename"])
            with Image.open(attachment.fp) as generated:
                self.assertEqual(generated.format, "GIF")
                self.assertEqual(generated.n_frames, 2)
                self.assertEqual(generated.info["loop"], 0)
                for index in range(generated.n_frames):
                    generated.seek(index)
                    self.assertEqual(generated.info["duration"], 120)
        finally:
            attachment.close()
        self.charge.assert_called_once_with(1, 250.0)
        self.refund.assert_not_called()

    async def test_gif_reference_edit_uses_selected_model_and_default_animation_settings(self):
        self._enable_gif_models()
        for model in ai_provider.AI_GIF_IMAGE_MODELS:
            with self.subTest(model=model):
                result = await self.cog._tool_generate_image({
                    "prompt": "Animate the reference", "model": model, "image_url": IMAGE_URL,
                    "output_format": "gif", "size": "512x288",
                }, self.context)
                self.assertTrue(result["used_reference_image"])
                request = self.request.await_args.kwargs
                self.assertEqual(request["model"], model)
                self.assertEqual(request["size"], "512x288")
                self.assertEqual(request["output_format"], "gif")
                self.assertEqual(request["extra_body"], {"frame_count": 9, "frame_duration_ms": 200})
                self.assertEqual(request["image"][0], "reference.png")

    async def test_gif_uses_configured_default_when_it_supports_animation(self):
        self._enable_gif_models()
        with patch("ai._get_ai_image_model", return_value="gpt-image-2.6-flare"):
            result = await self.cog._tool_generate_image({"prompt": "Animate a light", "output_format": "gif"}, self.context)
        self.assertEqual(result["model"], "gpt-image-2.6-flare")

    async def test_gif_never_switches_an_explicit_unsupported_model_or_enables_unconfigured_models(self):
        for extra in ({}, {"model": "gpt-image-2"}):
            result = await self.cog._tool_generate_image({
                "prompt": "Animate this", "output_format": "gif", "image_url": IMAGE_URL, **extra,
            }, self.context)
            self.assertIn("does not support animated GIF", result["error"])
            self.assertEqual(result["available_models"], [])
        self._enable_gif_models()
        result = await self.cog._tool_generate_image({
            "prompt": "Animate this", "model": "gpt-image-2", "output_format": "gif", "image_url": IMAGE_URL,
        }, self.context)
        self.assertEqual(result["available_models"], list(ai_provider.AI_GIF_IMAGE_MODELS))
        self.fetch.assert_not_awaited()
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    async def test_invalid_gif_options_are_rejected_before_download_or_charge(self):
        self._enable_gif_models()
        invalid_values = {
            "frame_count": [None, True, 1, 17, 2.5, "2"],
            "frame_duration_ms": [None, False, 19, 2001, 120.5, "120"],
            "size": ["0x256", "512x287", "-16x256", "512X288", "256", "16.0x256"],
        }
        for key, values in invalid_values.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    result = await self.cog._tool_generate_image({
                        "prompt": "Animate this", "output_format": "gif", "image_url": IMAGE_URL, key: value,
                    }, self.context)
                    self.assertIn("error", result)
        self.fetch.assert_not_awaited()
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    async def test_frame_options_require_gif_and_unknown_formats_are_rejected(self):
        for extra in ({"frame_count": 2}, {"output_format": "png", "frame_duration_ms": 120}, {"output_format": "svg"}):
            with self.subTest(extra=extra):
                result = await self.cog._tool_generate_image({"prompt": "Draw this", **extra}, self.context)
                self.assertIn("error", result)
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    async def test_output_extension_uses_image_bytes_when_metadata_is_incorrect(self):
        for image_format, expected_extension in (("GIF", "gif"), ("WEBP", "webp"), ("JPEG", "jpg")):
            with self.subTest(image_format=image_format):
                self.response.output_format = "png"
                self.response.data = [{"b64_json": base64.b64encode(image_bytes(image_format)).decode("ascii")}]
                result = await self.cog._tool_generate_image({"prompt": "Draw a light"}, self.context)
                self.assertTrue(result["attachments"][0]["filename"].endswith("." + expected_extension))

    async def test_static_formats_are_forwarded_without_animation_options(self):
        for output_format in ("png", "jpeg", "webp"):
            with self.subTest(output_format=output_format):
                self.response.data = [{"b64_json": base64.b64encode(image_bytes(output_format.upper())).decode("ascii")}]
                result = await self.cog._tool_generate_image({"prompt": "Draw a light", "output_format": output_format}, self.context)
                self.assertEqual(result["output_format"], output_format)
                self.assertEqual(self.request.await_args.kwargs["output_format"], output_format)
                self.assertNotIn("extra_body", self.request.await_args.kwargs)

    async def test_static_response_to_gif_request_refunds_and_preserves_previous_attachments(self):
        self._enable_gif_models()
        previous = {"filename": "previous.png", "content": self.png}
        self.context["pending_image_attachments"] = [previous]
        self.response.data.append({"b64_json": base64.b64encode(self.png).decode("ascii")})
        result = await self.cog._tool_generate_image({
            "prompt": "Animate a light", "output_format": "gif", "n": 2,
        }, self.context)
        self.assertIn("did not return an animated GIF", result["error"])
        self.refund.assert_called_once_with(1, 500.0)
        self.assertEqual(self.context["pending_image_attachments"], [previous])

    async def test_single_frame_gif_is_rejected_and_refunded(self):
        self._enable_gif_models()
        self.response.data = [{"b64_json": base64.b64encode(image_bytes("GIF")).decode("ascii")}]
        result = await self.cog._tool_generate_image({"prompt": "Animate a light", "output_format": "gif"}, self.context)
        self.assertIn("did not return an animated GIF", result["error"])
        self.refund.assert_called_once_with(1, 250.0)
        self.assertEqual(self.context.get("pending_image_attachments", []), [])

    def test_tool_schema_exposes_gif_models_and_frame_limits(self):
        self._enable_gif_models()
        tool = next(tool["function"] for tool in self.cog._build_ai_tools() if tool["function"]["name"] == "generate_image")
        properties = tool["parameters"]["properties"]
        self.assertIn("gif", properties["output_format"]["enum"])
        self.assertEqual((properties["frame_count"]["minimum"], properties["frame_count"]["maximum"]), (2, 16))
        self.assertEqual((properties["frame_duration_ms"]["minimum"], properties["frame_duration_ms"]["maximum"]), (20, 2000))
        for model in ai_provider.AI_GIF_IMAGE_MODELS:
            self.assertIn(model, properties["model"]["enum"])
            self.assertIn(model, tool["description"])

    async def test_current_attachment_is_uploaded_without_vision_analysis(self):
        self.context["request_image_attachment"] = SimpleNamespace(url=IMAGE_URL)
        with patch.object(self.cog, "_analyze_image_bytes_for_tool", AsyncMock()) as analyze:
            result = await self.cog._tool_generate_image({
                "prompt": "Turn this into a watercolor", "source": "current_attachment",
            }, self.context)
        self.assertTrue(result["used_reference_image"])
        self.assertEqual(result["delivered_count"], 1)
        self.fetch.assert_awaited_once_with(IMAGE_URL)
        filename, content, mime = self.request.await_args.kwargs["image"]
        self.assertEqual((filename, mime), ("reference.png", "image/png"))
        with Image.open(io.BytesIO(content)) as reference:
            self.assertEqual(reference.size, (8, 6))
        analyze.assert_not_awaited()
        self.assertEqual(self.context["pending_image_attachments"][0]["content"], self.png)

    async def test_discord_url_reference_is_uploaded(self):
        result = await self.cog._tool_generate_image({
            "prompt": "Change the background", "image_url": IMAGE_URL,
        }, self.context)
        self.assertTrue(result["used_reference_image"])
        self.fetch.assert_awaited_once_with(IMAGE_URL)

    async def test_all_current_attachments_are_uploaded_in_order_without_analysis(self):
        self.context["request_image_attachments"] = [
            SimpleNamespace(url=IMAGE_URL), SimpleNamespace(url=SECOND_IMAGE_URL),
        ]
        self.fetch.side_effect = [(self.png, None), (image_bytes(color=(90, 80, 70)), None)]
        with patch.object(self.cog, "_analyze_image_bytes_for_tool", AsyncMock()) as analyze:
            result = await self.cog._tool_generate_image({
                "prompt": "Use the first character with the second image's colors",
                "source": "current_attachments",
            }, self.context)

        self.assertEqual(result["reference_image_count"], 2)
        self.assertTrue(result["used_reference_image"])
        self.assertEqual(self.fetch.await_args_list, [call(IMAGE_URL), call(SECOND_IMAGE_URL)])
        references = self.request.await_args.kwargs["image"]
        self.assertEqual([item[0] for item in references], ["reference-1.png", "reference-2.png"])
        for reference, expected_color in zip(references, [(20, 40, 60), (90, 80, 70)]):
            self.assertEqual(reference[2], "image/png")
            with Image.open(io.BytesIO(reference[1])) as decoded:
                self.assertEqual(decoded.convert("RGB").getpixel((0, 0)), expected_color)
        analyze.assert_not_awaited()
        self.charge.assert_called_once_with(1, 250.0)

    async def test_single_attachment_source_still_selects_only_the_first_image(self):
        self.context["request_image_attachments"] = [
            SimpleNamespace(url=IMAGE_URL), SimpleNamespace(url=SECOND_IMAGE_URL),
        ]
        result = await self.cog._tool_generate_image({
            "prompt": "Edit the first image", "source": "current_attachment",
        }, self.context)
        self.assertEqual(result["reference_image_count"], 1)
        self.fetch.assert_awaited_once_with(IMAGE_URL)
        self.assertEqual(self.request.await_args.kwargs["image"][0], "reference.png")

    async def test_plural_source_accepts_legacy_single_attachment_context(self):
        self.context["request_image_attachment"] = SimpleNamespace(url=IMAGE_URL)
        result = await self.cog._tool_generate_image({
            "prompt": "Edit this", "source": "current_attachments",
        }, self.context)
        self.assertEqual(result["reference_image_count"], 1)
        self.fetch.assert_awaited_once_with(IMAGE_URL)

    async def test_url_list_accepts_sixteen_reference_images(self):
        urls = [f"https://cdn.discordapp.com/attachments/1/2/reference-{index}.png" for index in range(16)]
        result = await self.cog._tool_generate_image({
            "prompt": "Combine these references", "image_urls": urls,
        }, self.context)
        self.assertEqual(result["reference_image_count"], 16)
        self.assertEqual(len(self.request.await_args.kwargs["image"]), 16)
        self.assertEqual(self.fetch.await_args_list, [call(url) for url in urls])
        self.charge.assert_called_once_with(1, 250.0)

    async def test_too_many_references_are_rejected_before_download_or_charge(self):
        urls = [f"https://cdn.discordapp.com/attachments/1/2/reference-{index}.png" for index in range(17)]
        self.context["request_image_attachments"] = [SimpleNamespace(url=url) for url in urls]
        for arguments in ({"image_urls": urls}, {"source": "current_attachments"}):
            with self.subTest(arguments=arguments):
                result = await self.cog._tool_generate_image({"prompt": "Edit these", **arguments}, self.context)
                self.assertIn("limit is 16", result["error"])
        self.fetch.assert_not_awaited()
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    async def test_malformed_url_lists_are_rejected_before_download_or_charge(self):
        for urls in (IMAGE_URL, None, [], [None], [123], [""]):
            with self.subTest(urls=urls):
                result = await self.cog._tool_generate_image({
                    "prompt": "Edit these", "image_urls": urls,
                }, self.context)
                self.assertIn("non-empty array", result["error"])
        self.fetch.assert_not_awaited()
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    async def test_invalid_later_url_is_rejected_before_any_download(self):
        result = await self.cog._tool_generate_image({
            "prompt": "Combine these", "image_urls": [IMAGE_URL, "https://example.com/style.png"],
        }, self.context)
        self.assertIn("https URLs", result["error"])
        self.fetch.assert_not_awaited()
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    async def test_invalid_later_reference_rejects_the_whole_request_before_charge(self):
        self.fetch.side_effect = [(self.png, None), (b"not an image", None)]
        result = await self.cog._tool_generate_image({
            "prompt": "Combine these", "image_urls": [IMAGE_URL, SECOND_IMAGE_URL],
        }, self.context)
        self.assertIn("reference image 2 is invalid", result["error"])
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    async def test_later_reference_download_failure_is_not_silently_omitted(self):
        self.fetch.side_effect = [(self.png, None), (None, "Discord CDN returned HTTP 404")]
        result = await self.cog._tool_generate_image({
            "prompt": "Combine these", "image_urls": [IMAGE_URL, SECOND_IMAGE_URL],
        }, self.context)
        self.assertIn("reference image 2 download failed", result["error"])
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    def test_runtime_context_identifies_all_images_and_their_order(self):
        self.context["request_image_attachments"] = [
            SimpleNamespace(filename="character.png", url=IMAGE_URL),
            SimpleNamespace(filename="style.png", url=SECOND_IMAGE_URL),
        ]
        with patch("ai._is_ai_vision_model", return_value=False):
            context = self.cog._build_runtime_prompt_context(self.context)
        self.assertIn("2 image(s), in upload order", context)
        self.assertIn(f"1. character.png: {IMAGE_URL}", context)
        self.assertIn(f"2. style.png: {SECOND_IMAGE_URL}", context)
        self.assertIn("generate_image source=current_attachments", context)
        self.assertIn("cannot see them directly", context)

    async def test_newly_tagged_model_can_receive_images(self):
        self.input_models.return_value = ["gpt-image-2", "another-image-model"]
        result = await self.cog._tool_generate_image({
            "prompt": "Edit this", "model": "another-image-model", "image_url": IMAGE_URL,
        }, self.context)
        self.assertTrue(result["used_reference_image"])
        self.assertEqual(result["cost"], 100.0)
        self.assertEqual(self.request.await_args.kwargs["model"], "another-image-model")

    async def test_unmarked_model_rejects_reference_before_download_or_charge(self):
        result = await self.cog._tool_generate_image({
            "prompt": "Edit this", "model": "another-image-model", "image_url": IMAGE_URL,
        }, self.context)
        self.assertIn("does not support image input", result["error"])
        self.assertEqual(result["available_models"], ["gpt-image-2"])
        self.fetch.assert_not_awaited()
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    async def test_invalid_sources_are_rejected_before_charge(self):
        for arguments in (
            {"source": "current_attachment", "image_url": IMAGE_URL},
            {"source": "current_attachment", "image_urls": [IMAGE_URL]},
            {"source": "current_attachments", "image_urls": [IMAGE_URL]},
            {"source": "unknown"},
            {"source": "current_attachment"},
            {"source": "current_attachments"},
            {"image_url": "https://example.com/reference.png"},
            {"image_url": "http://cdn.discordapp.com/reference.png"},
        ):
            with self.subTest(arguments=arguments):
                result = await self.cog._tool_generate_image({"prompt": "Edit this", **arguments}, self.context)
                self.assertIn("error", result)
        self.fetch.assert_not_awaited()
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    async def test_invalid_or_empty_image_is_rejected_before_charge(self):
        for content in (b"not an image", b""):
            with self.subTest(content=content):
                self.fetch.return_value = (content, None)
                result = await self.cog._tool_generate_image({
                    "prompt": "Edit this", "image_url": IMAGE_URL,
                }, self.context)
                self.assertIn("error", result)
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    async def test_download_failure_is_rejected_before_charge(self):
        self.fetch.return_value = (None, "Discord CDN returned HTTP 404")
        result = await self.cog._tool_generate_image({
            "prompt": "Edit this", "image_url": IMAGE_URL,
        }, self.context)
        self.assertIn("404", result["error"])
        self.charge.assert_not_called()
        self.request.assert_not_awaited()

    async def test_download_exception_is_rejected_before_charge(self):
        self.fetch.side_effect = aiohttp.ClientError("download failed")
        result = await self.cog._tool_generate_image({
            "prompt": "Edit this", "image_url": IMAGE_URL,
        }, self.context)
        self.assertIn("download failed", result["error"])
        self.charge.assert_not_called()

    async def test_oversized_reference_is_rejected_before_charge(self):
        with patch.object(self.cog, "IMAGE_ANALYZE_MAX_BYTES", len(self.png) - 1):
            result = await self.cog._tool_generate_image({
                "prompt": "Edit this", "image_url": IMAGE_URL,
            }, self.context)
        self.assertIn("too large", result["error"])
        self.charge.assert_not_called()

    def test_reference_conversion_accepts_gif_and_webp(self):
        for image_format in ("GIF", "WEBP", "JPEG"):
            with self.subTest(image_format=image_format):
                normalized = self.cog._prepare_image_generation_reference(image_bytes(image_format))
                with Image.open(io.BytesIO(normalized)) as reference:
                    self.assertEqual(reference.format, "PNG")
                    self.assertEqual(reference.size, (8, 6))

    def test_reference_conversion_checks_pixels_and_output_size(self):
        with patch.object(AICommands, "EXTERNAL_IMAGE_MAX_PIXELS", 47):
            with self.assertRaisesRegex(ValueError, "too many pixels"):
                self.cog._prepare_image_generation_reference(self.png)
        with patch.object(AICommands, "IMAGE_ANALYZE_MAX_BYTES", 1):
            with self.assertRaisesRegex(ValueError, "too large after conversion"):
                self.cog._prepare_image_generation_reference(self.png)

    async def test_edit_api_failure_refunds_and_preserves_previous_attachments(self):
        previous = {"filename": "previous.png", "content": self.png}
        self.context["pending_image_attachments"] = [previous]
        self.request.side_effect = RuntimeError("provider unavailable")
        result = await self.cog._tool_generate_image({
            "prompt": "Combine these", "image_urls": [IMAGE_URL, SECOND_IMAGE_URL],
        }, self.context)
        self.assertIn("provider unavailable", result["error"])
        self.request.assert_awaited_once()
        self.assertEqual(len(self.request.await_args.kwargs["image"]), 2)
        self.charge.assert_called_once_with(1, 250.0)
        self.refund.assert_called_once_with(1, 250.0)
        self.assertEqual(self.context["pending_image_attachments"], [previous])

    async def test_partial_delivery_refunds_missing_images(self):
        result = await self.cog._tool_generate_image({
            "prompt": "Edit this", "image_url": IMAGE_URL, "n": 2,
        }, self.context)
        self.assertEqual(result["delivered_count"], 1)
        self.assertEqual(result["cost"], 250.0)
        self.charge.assert_called_once_with(1, 500.0)
        self.refund.assert_called_once_with(1, 250.0)

    async def test_invalid_second_output_removes_only_new_attachments_and_refunds(self):
        previous = {"filename": "previous.png", "content": self.png}
        self.context["pending_image_attachments"] = [previous]
        self.response.data.append({"b64_json": "invalid"})
        result = await self.cog._tool_generate_image({
            "prompt": "Edit this", "image_url": IMAGE_URL, "n": 2,
        }, self.context)
        self.assertIn("error", result)
        self.refund.assert_called_once_with(1, 500.0)
        self.assertEqual(self.context["pending_image_attachments"], [previous])

    def test_tool_schema_exposes_reference_inputs_and_model_capabilities(self):
        tool = next(tool["function"] for tool in self.cog._build_ai_tools()
                    if tool["function"]["name"] == "generate_image")
        properties = tool["parameters"]["properties"]
        self.assertEqual(properties["source"]["enum"], ["current_attachment", "current_attachments"])
        self.assertIn("image_url", properties)
        self.assertEqual(properties["image_urls"]["type"], "array")
        self.assertEqual(properties["image_urls"]["maxItems"], 16)
        self.assertEqual(properties["model"]["enum"], ["another-image-model", "gpt-image-2"])
        self.assertIn("Models supporting image input: gpt-image-2.", tool["description"])

    async def test_owner_can_toggle_image_input_tag(self):
        ctx = SimpleNamespace(send=AsyncMock())
        with patch("ai._set_ai_image_input_models") as setter:
            await AICommands.ai_config_image_input_tag_text.callback(
                self.cog, ctx, model="another-image-model", enabled="on",
            )
        setter.assert_called_once_with(["gpt-image-2", "another-image-model"])
        with patch("ai._set_ai_image_input_models") as setter:
            await AICommands.ai_config_image_input_tag_text.callback(
                self.cog, ctx, model="gpt-image-2", enabled="off",
            )
        setter.assert_called_once_with(["another-image-model"])

    async def test_owner_command_rejects_unknown_model_and_invalid_toggle(self):
        ctx = SimpleNamespace(send=AsyncMock())
        with patch("ai._set_ai_image_input_models") as setter:
            for model, enabled in (("unknown", "on"), ("gpt-image-2", "maybe")):
                await AICommands.ai_config_image_input_tag_text.callback(
                    self.cog, ctx, model=model, enabled=enabled,
                )
        setter.assert_not_called()


class AIImageEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_gif_fields_reach_json_generation_and_multipart_edit_requests(self):
        cog = AICommands(SimpleNamespace())
        paths = []

        def handle(request):
            paths.append(request.url.path)
            if request.url.path.endswith("/edits"):
                headers = f"Content-Type: {request.headers['content-type']}\r\nMIME-Version: 1.0\r\n\r\n".encode()
                multipart = BytesParser(policy=default).parsebytes(headers + request.read())
                fields = {
                    part.get_param("name", header="content-disposition"): part.get_payload(decode=True).decode()
                    for part in multipart.iter_parts() if not part.get_filename()
                }
                self.assertTrue(any(part.get_filename() == "reference.png" for part in multipart.iter_parts()))
            else:
                fields = json.loads(request.read())
            self.assertEqual(fields["output_format"], "gif")
            self.assertEqual(int(fields["frame_count"]), 2)
            self.assertEqual(int(fields["frame_duration_ms"]), 120)
            self.assertNotIn("extra_body", fields)
            self.assertNotIn("stream", fields)
            return httpx.Response(200, json={"created": 0, "data": []})

        with OpenAI(
            api_key="test-key", base_url="https://mock.invalid/v1", max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(handle)),
        ) as client:
            with patch("ai._create_ai_client", return_value=client):
                for references in ({}, {"image": ("reference.png", image_bytes(), "image/png")}):
                    await cog._create_image_generation_response(
                        model="gpt-image-2.6", prompt="Animate a light", output_format="gif", size="auto",
                        extra_body={"frame_count": 2, "frame_duration_ms": 120}, **references,
                    )
        self.assertEqual(paths, ["/v1/images/generations", "/v1/images/edits"])

    async def test_multiple_images_are_encoded_as_separate_multipart_uploads(self):
        cog = AICommands(SimpleNamespace())
        references = [
            ("reference-1.png", image_bytes(), "image/png"),
            ("reference-2.png", image_bytes(color=(90, 80, 70)), "image/png"),
        ]
        requests = []

        def handle(request):
            requests.append(request)
            headers = f"Content-Type: {request.headers['content-type']}\r\nMIME-Version: 1.0\r\n\r\n".encode()
            multipart = BytesParser(policy=default).parsebytes(headers + request.read())
            uploads = [
                part for part in multipart.iter_parts()
                if part.get_param("name", header="content-disposition") == "image[]"
            ]
            self.assertEqual(len(uploads), 2)
            for upload, (filename, content, mime) in zip(uploads, references):
                self.assertEqual(upload.get_filename(), filename)
                self.assertEqual(upload.get_content_type(), mime)
                self.assertEqual(upload.get_payload(decode=True), content)
            return httpx.Response(200, json={"created": 0, "data": []})

        with OpenAI(
            api_key="test-key", base_url="https://mock.invalid/v1",
            http_client=httpx.Client(transport=httpx.MockTransport(handle)),
        ) as client:
            with patch("ai._create_ai_client", return_value=client):
                await cog._create_image_generation_response(
                    model="gpt-image-2", prompt="Combine these references", image=references,
                )
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].url.path, "/v1/images/edits")

    async def test_generation_and_edit_requests_use_the_corresponding_endpoint(self):
        cog = AICommands(SimpleNamespace())
        response = SimpleNamespace(data=[])
        client = SimpleNamespace(images=SimpleNamespace(
            generate=Mock(return_value=response), edit=Mock(return_value=response),
        ))
        with patch("ai._create_ai_client", return_value=client):
            await cog._create_image_generation_response(model="gpt-image-2", prompt="Draw a cat")
            reference = ("reference.png", image_bytes(), "image/png")
            await cog._create_image_generation_response(
                model="gpt-image-2", prompt="Edit this cat", image=reference,
            )
        client.images.generate.assert_called_once_with(model="gpt-image-2", prompt="Draw a cat")
        client.images.edit.assert_called_once_with(model="gpt-image-2", prompt="Edit this cat", image=reference)


class AIMultipleImageMessageTests(unittest.TestCase):
    def test_vision_messages_preserve_image_order_and_original_content(self):
        first = image_bytes()
        second = image_bytes("JPEG")
        text = {"type": "text", "text": "Use the first character in the second style"}
        messages = [
            {"role": "user", "content": "previous question"},
            {"role": "assistant", "content": "previous answer"},
            {"role": "user", "content": [text]},
        ]
        prepared = ai_provider.attach_image_to_messages(messages, [first, second])
        self.assertEqual(prepared[:2], messages[:2])
        self.assertEqual(messages[-1]["content"], [text])
        self.assertEqual(prepared[-1]["content"][0], text)
        for part, content, mime in zip(
            prepared[-1]["content"][1:], [first, second], ["image/png", "image/jpeg"],
        ):
            header, encoded = part["image_url"]["url"].split(",", 1)
            self.assertEqual(header, f"data:{mime};base64")
            self.assertEqual(base64.b64decode(encoded), content)
        self.assertEqual(len(prepared[-1]["content"]), 3)


if __name__ == "__main__":
    unittest.main()
