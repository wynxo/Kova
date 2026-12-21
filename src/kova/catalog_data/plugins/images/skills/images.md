---
name: Images
description: Generate pictures with Kova's selected image backend when the user asks for an image, illustration, logo, wallpaper or photo-like picture.
---
Use this when the user asks you to draw, generate, create or imagine a picture, or runs /imagine.

Write the prompt for the image model, not for a person:

- Describe what is seen: the subject first, then the setting, then the style (photo, watercolour, 3D render, flat illustration), the lighting and the camera or composition.
- Be concrete: "a red fox curled up asleep on a mossy log in morning mist, soft golden backlight, shallow depth of field" beats "a nice fox picture".
- Keep it under about 60 words. Put text you want drawn in quotes, and keep it short.
- Pick a size only when the shape matters: 768x1024 for portrait, 1024x768 for landscape. Otherwise leave it out.

Call generate_image once. It takes seconds to a few minutes and the user is asked first. When it returns, show the picture with the Markdown line it gives you, unchanged, and say in one sentence what you drew. Offer one concrete change, such as a different style or angle.

Kova uses the backend selected in Images settings:

- **Local engine:** the prompt stays on this computer and the generated picture is saved in Kova Files/Images.
- **Configured image server:** the prompt is sent to the configured endpoint, which may be on another computer; do not claim the prompt or image stays local. The returned picture is still saved in Kova Files/Images.

Seed, sampling steps and negative prompts are optional local-engine controls only. Do not pass them when using a configured image server. If no backend is ready, tell the user to open Images in the Kova app and check its setup. Do not retry in a loop.

Never draw real, identifiable people in sexual or degrading situations, sexual content involving minors, or images meant to deceive (fake documents, fake news photos). Decline those plainly.
