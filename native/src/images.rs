//! Image generation through Kova's local engine or an explicitly configured image server. The
//! page shows the active backend, available local models, a prompt composer, and the saved gallery.

use std::collections::{HashMap, HashSet};
use std::sync::Mutex;

use rune::{El, Pixels, ScrollSpec, SurfaceFit, TextEdit, TextStyle, col, el, row, spacer, text_input};
use serde_json::Value;

use crate::gfx::{GLOW, GRAIN, GRAIN_GRADIENT, MESH, SHIMMER, fx};
use crate::style::*;
use crate::State;

/// Keep native decoding consistent with the server's accepted PNG dimensions.
const MAX_IMAGE_DIMENSION: u32 = 8_192;
const MAX_IMAGE_PIXELS: u64 = 40_000_000;
/// Interlaced previews are rejected before allocating a frame larger than 8 MiB.
const MAX_DECODE_BYTES: usize = 8 * 1024 * 1024;

/// The gallery retains small RGBA previews, never original-resolution pixel buffers.
const MAX_THUMBNAIL_DIMENSION: u32 = 256;
const MAX_THUMBNAIL_BYTES: usize =
    (MAX_THUMBNAIL_DIMENSION as usize) * (MAX_THUMBNAIL_DIMENSION as usize) * 4;

/// Full-resolution pixels are fetched only while an image is open.
const MAX_FULL_IMAGE_BYTES: usize = 80 * 1024 * 1024;
const MAX_FULL_IMAGE_PIXELS: u64 = (MAX_FULL_IMAGE_BYTES / 4) as u64;

/// Upper bound for PNG decoder-owned scratch/intermediate allocations. This does not
/// include caller-owned output pixels, which are separately capped above.
const MAX_DECODER_BYTES: usize = 8 * 1024 * 1024;

/// PNG decoding is serialized across thumbnail workers and full-size viewer requests.
/// This bounds aggregate in-flight decoder memory independently of the HTTP batch size.
static IMAGE_DECODE_LOCK: Mutex<()> = Mutex::new(());

fn image_dimensions_supported(width: u32, height: u32) -> bool {
    width > 0
        && height > 0
        && width <= MAX_IMAGE_DIMENSION
        && height <= MAX_IMAGE_DIMENSION
        && u64::from(width) * u64::from(height) <= MAX_IMAGE_PIXELS
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Shape {
    #[default]
    Square,
    Portrait,
    Landscape,
}

impl Shape {
    fn label(self) -> &'static str {
        match self {
            Shape::Square => "Square",
            Shape::Portrait => "Portrait",
            Shape::Landscape => "Landscape",
        }
    }

    /// The size to ask for, from what the active model offers.
    fn size(self, sizes: &[String]) -> Option<String> {
        let wanted = |w: u32, h: u32| sizes.iter().find(|s| {
            let mut parts = s.split('x').map(|v| v.parse::<u32>().unwrap_or(0));
            let (sw, sh) = (parts.next().unwrap_or(0), parts.next().unwrap_or(0));
            (w == 0 || (sw > sh) == (w > h)) && (sw == sh) == (w == h)
        }).cloned();
        match self {
            Shape::Square => wanted(1, 1),
            Shape::Portrait => wanted(2, 3),
            Shape::Landscape => wanted(3, 2),
        }
    }
}

#[derive(Default)]
pub struct Images {
    /// `GET /images`, once it answers.
    pub status: Option<Value>,
    pub gallery: Vec<Value>,
    pub thumbs: HashMap<String, Pixels>,
    /// Names in the current thumbnail fetch batch; prevents duplicate requests.
    pub loading_thumbs: HashSet<String>,
    /// Failed names are skipped until the gallery is explicitly refreshed.
    pub failed_thumbs: HashSet<String>,
    pub prompt: TextEdit,
    pub shape: Shape,
    pub advanced: bool,
    pub seed: TextEdit,
    pub steps: TextEdit,
    pub negative: TextEdit,
    pub drawing: bool,
    pub error: Option<String>,
    /// A model downloading: id, bytes done, bytes in all.
    pub installing: Option<(String, u64, u64)>,
    /// The picture shown in the full-size viewer.
    pub open: Option<String>,
    /// Full-resolution pixels for the currently open image, loaded on demand.
    pub full_image: Option<(String, Pixels)>,
    /// At most one full-resolution image fetch/decode is in flight.
    pub loading_full_image: Option<String>,
    /// Safe, user-facing explanation when a full-resolution image cannot be loaded.
    pub full_image_error: Option<String>,
}

// -------------------------------------------------------------------------------------------------
// Server calls

pub fn refresh(s: &mut State) {
    crate::call(s, |api| (api.images(), api.gallery()), |s, (status, gallery)| {
        if let Ok(status) = status {
            s.images.status = Some(status);
        }
        if let Ok(gallery) = gallery {
            s.images.gallery = gallery;
            s.images.failed_thumbs.clear();
            load_thumbs(s);
        }
    });
}

/// Pick the next batch without duplicating loaded, failed or in-flight thumbnails.
fn next_thumbnail_batch(
    gallery: &[Value],
    loaded: &HashSet<String>,
    loading: &HashSet<String>,
    failed: &HashSet<String>,
) -> Vec<String> {
    if !loading.is_empty() {
        return Vec::new();
    }
    gallery.iter()
        .filter_map(|row| row.get("name").and_then(Value::as_str).map(str::to_owned))
        .filter(|name| !loaded.contains(name) && !loading.contains(name) && !failed.contains(name))
        .take(24)
        .collect()
}

/// Fetch and decode pictures in sequential batches off the UI thread.
fn load_thumbs(s: &mut State) {
    let loaded: HashSet<String> = s.images.thumbs.keys().cloned().collect();
    let wanted = next_thumbnail_batch(
        &s.images.gallery, &loaded, &s.images.loading_thumbs, &s.images.failed_thumbs,
    );
    if wanted.is_empty() {
        return;
    }
    for name in &wanted {
        s.images.loading_thumbs.insert(name.clone());
    }
    for name in wanted {
        crate::call(s, {
            let name = name.clone();
            move |api| api.picture(&name).ok().and_then(|bytes| decode(&bytes))
        }, move |s, decoded| {
            s.images.loading_thumbs.remove(&name);
            if let Some((w, h, rgba)) = decoded {
                let pixels = Pixels::new();
                pixels.set(w, h, rgba);
                s.images.thumbs.insert(name.clone(), pixels);
                s.images.failed_thumbs.remove(&name);
            } else {
                // A missing or invalid image must not be retried forever while
                // the same gallery is active. A later refresh clears this set.
                s.images.failed_thumbs.insert(name.clone());
            }
            // Start the next group only after every request in this one settles.
            if s.images.loading_thumbs.is_empty() {
                load_thumbs(s);
            }
        });
    }
}

fn checked_png_decoder(
    bytes: &[u8],
) -> Option<(png::Decoder<std::io::Cursor<&[u8]>>, u32, u32, bool)> {
    let mut decoder = png::Decoder::new(std::io::Cursor::new(bytes));
    decoder.set_ignore_text_chunk(true);
    decoder.set_ignore_iccp_chunk(true);
    decoder.set_limits(png::Limits { bytes: MAX_DECODER_BYTES });
    decoder.set_transformations(png::Transformations::EXPAND | png::Transformations::STRIP_16);

    // Read only IHDR first. Reject hostile dimensions before read_info() or any
    // frame-sized output calculation/allocation can occur.
    let (width, height, interlaced) = {
        let header = decoder.read_header_info().ok()?;
        (header.width, header.height, header.interlaced)
    };
    if !image_dimensions_supported(width, height) {
        return None;
    }
    Some((decoder, width, height, interlaced))
}

fn full_image_dimensions_supported(width: u32, height: u32) -> bool {
    image_dimensions_supported(width, height)
        && u64::from(width) * u64::from(height) <= MAX_FULL_IMAGE_PIXELS
}

fn rgba_pixel(data: &[u8], index: usize, color: png::ColorType) -> Option<[u8; 4]> {
    let channels = match color {
        png::ColorType::Rgba => 4,
        png::ColorType::Rgb => 3,
        png::ColorType::GrayscaleAlpha => 2,
        png::ColorType::Grayscale => 1,
        _ => return None,
    };
    let start = index.checked_mul(channels)?;
    let pixel = data.get(start..start.checked_add(channels)?)?;
    Some(match color {
        png::ColorType::Rgba => [pixel[0], pixel[1], pixel[2], pixel[3]],
        png::ColorType::Rgb => [pixel[0], pixel[1], pixel[2], 255],
        png::ColorType::GrayscaleAlpha => [pixel[0], pixel[0], pixel[0], pixel[1]],
        png::ColorType::Grayscale => [pixel[0], pixel[0], pixel[0], 255],
        _ => return None,
    })
}

fn thumbnail_dimensions(width: u32, height: u32) -> (u32, u32, u32) {
    let scale = width.div_ceil(MAX_THUMBNAIL_DIMENSION)
        .max(height.div_ceil(MAX_THUMBNAIL_DIMENSION))
        .max(1);
    (width.div_ceil(scale), height.div_ceil(scale), scale)
}

fn thumbnail_from_frame(
    width: u32,
    height: u32,
    line_size: usize,
    color: png::ColorType,
    data: &[u8],
) -> Option<(u32, u32, Vec<u8>)> {
    let (thumb_width, thumb_height, scale) = thumbnail_dimensions(width, height);
    let output_size = (thumb_width as usize)
        .checked_mul(thumb_height as usize)?
        .checked_mul(4)?;
    if output_size > MAX_THUMBNAIL_BYTES {
        return None;
    }

    let mut rgba = Vec::with_capacity(output_size);
    for y in (0..height).step_by(scale as usize) {
        let start = (y as usize).checked_mul(line_size)?;
        let row = data.get(start..start.checked_add(line_size)?)?;
        for x in (0..width).step_by(scale as usize) {
            rgba.extend_from_slice(&rgba_pixel(row, x as usize, color)?);
        }
    }
    (rgba.len() == output_size).then_some((thumb_width, thumb_height, rgba))
}

/// Decode a PNG to a bounded RGBA8 gallery preview. Non-interlaced images are
/// processed one row at a time. Interlaced images use a capped frame buffer;
/// the global lock ensures only one such allocation can be active at once.
pub fn decode(bytes: &[u8]) -> Option<(u32, u32, Vec<u8>)> {
    let _guard = IMAGE_DECODE_LOCK.lock().ok()?;
    let (decoder, width, height, interlaced) = checked_png_decoder(bytes)?;
    let mut reader = decoder.read_info().ok()?;

    if interlaced {
        let output_size = reader.output_buffer_size()?;
        if output_size > MAX_DECODE_BYTES {
            return None;
        }
        let mut buffer = vec![0; output_size];
        let info = reader.next_frame(&mut buffer).ok()?;
        reader.finish().ok()?;
        return thumbnail_from_frame(
            info.width,
            info.height,
            info.line_size,
            info.color_type,
            &buffer[..info.buffer_size()],
        );
    }

    let (color, _) = reader.output_color_type();
    let (thumb_width, thumb_height, scale) = thumbnail_dimensions(width, height);
    let output_size = (thumb_width as usize)
        .checked_mul(thumb_height as usize)?
        .checked_mul(4)?;
    if output_size > MAX_THUMBNAIL_BYTES {
        return None;
    }
    let mut rgba = Vec::with_capacity(output_size);
    let mut row_number = 0u32;
    while let Some(row) = reader.next_row().ok()? {
        if row_number % scale == 0 {
            for x in (0..width).step_by(scale as usize) {
                rgba.extend_from_slice(&rgba_pixel(row.data(), x as usize, color)?);
            }
        }
        row_number += 1;
    }
    if row_number != height || rgba.len() != output_size {
        return None;
    }
    reader.finish().ok()?;
    Some((thumb_width, thumb_height, rgba))
}

/// Decode the selected gallery image at its original resolution. The viewer
/// has its own explicit pixel budget; oversized images keep their bounded preview.
fn decode_full(bytes: &[u8]) -> Option<(u32, u32, Vec<u8>)> {
    let _guard = IMAGE_DECODE_LOCK.lock().ok()?;
    let (decoder, width, height, interlaced) = checked_png_decoder(bytes)?;
    if !full_image_dimensions_supported(width, height) {
        return None;
    }
    let mut reader = decoder.read_info().ok()?;

    if interlaced {
        let output_size = reader.output_buffer_size()?;
        if output_size > MAX_FULL_IMAGE_BYTES {
            return None;
        }
        let mut buffer = vec![0; output_size];
        let info = reader.next_frame(&mut buffer).ok()?;
        reader.finish().ok()?;
        let data = &buffer[..info.buffer_size()];
        let rgba_size = (info.width as usize)
            .checked_mul(info.height as usize)?
            .checked_mul(4)?;
        if rgba_size > MAX_FULL_IMAGE_BYTES {
            return None;
        }
        let mut rgba = Vec::with_capacity(rgba_size);
        for y in 0..info.height {
            let start = (y as usize).checked_mul(info.line_size)?;
            let row = data.get(start..start.checked_add(info.line_size)?)?;
            for x in 0..info.width {
                rgba.extend_from_slice(&rgba_pixel(row, x as usize, info.color_type)?);
            }
        }
        return (rgba.len() == rgba_size).then_some((info.width, info.height, rgba));
    }

    let (color, _) = reader.output_color_type();
    let output_size = (width as usize).checked_mul(height as usize)?.checked_mul(4)?;
    if output_size > MAX_FULL_IMAGE_BYTES {
        return None;
    }
    let mut rgba = Vec::with_capacity(output_size);
    let mut row_number = 0u32;
    while let Some(row) = reader.next_row().ok()? {
        for x in 0..width {
            rgba.extend_from_slice(&rgba_pixel(row.data(), x as usize, color)?);
        }
        row_number += 1;
    }
    if row_number != height || rgba.len() != output_size {
        return None;
    }
    reader.finish().ok()?;
    Some((width, height, rgba))
}

/// Request a full-resolution copy only after the user opens a gallery item.
/// A second selection waits for the current request instead of creating a queue
/// of large decoded frames.
fn request_full_image(s: &mut State, name: String) {
    if s.images.loading_full_image.is_some() {
        return;
    }
    s.images.loading_full_image = Some(name.clone());
    crate::call(s, {
        let requested = name.clone();
        move |api| api.picture(&requested).ok().and_then(|bytes| decode_full(&bytes))
    }, move |s, result| {
        s.images.loading_full_image = None;
        if s.images.open.as_deref() == Some(name.as_str()) {
            match result {
                Some((width, height, rgba)) => {
                    let pixels = Pixels::new();
                    pixels.set(width, height, rgba);
                    s.images.full_image = Some((name.clone(), pixels));
                    s.images.full_image_error = None;
                }
                None => {
                    s.images.full_image_error = Some(
                        "The full-size image exceeds the viewer's memory limit or could not be decoded. Showing the preview.".into()
                    );
                }
            }
        }
        if let Some(next) = s.images.open.clone() {
            // The same failed selection must stay on its preview; only a newer
            // selection is queued after the current in-flight request completes.
            if next != name
                && s.images.full_image.as_ref().map(|(loaded, _)| loaded.as_str()) != Some(next.as_str())
            {
                request_full_image(s, next);
            }
        }
    });
}

fn open_image(s: &mut State, name: &str) {
    s.images.open = Some(name.to_owned());
    if s.images.full_image.as_ref().map(|(loaded, _)| loaded.as_str()) == Some(name) {
        return;
    }
    s.images.full_image = None;
    s.images.full_image_error = None;
    request_full_image(s, name.to_owned());
}

fn generation_options(images: &Images) -> Result<(Option<u32>, Option<u32>, Option<String>), String> {
    let seed_text = images.seed.text.trim();
    let seed = if seed_text.is_empty() {
        None
    } else {
        let value = seed_text.parse::<u32>().map_err(|_| "Seed must be a whole number from 0 to 2147483647.".to_string())?;
        if value > 2_147_483_647 {
            return Err("Seed must be a whole number from 0 to 2147483647.".into());
        }
        Some(value)
    };

    let steps_text = images.steps.text.trim();
    let steps = if steps_text.is_empty() {
        None
    } else {
        let value = steps_text.parse::<u32>().map_err(|_| "Steps must be a whole number from 1 to 60.".to_string())?;
        if !(1..=60).contains(&value) {
            return Err("Steps must be a whole number from 1 to 60.".into());
        }
        Some(value)
    };

    let negative = images.negative.text.trim();
    if negative.chars().count() > 2_000 {
        return Err("Keep the negative prompt under 2000 characters.".into());
    }
    Ok((seed, steps, (!negative.is_empty()).then(|| negative.to_owned())))
}

fn generate(s: &mut State) {
    let prompt = s.images.prompt.text.trim().to_owned();
    if prompt.is_empty() || s.images.drawing {
        return;
    }
    if prompt.chars().count() > 2_000 {
        s.images.error = Some("Keep the prompt under 2000 characters.".into());
        return;
    }
    let (seed, steps, negative) = match generation_options(&s.images) {
        Ok(options) => options,
        Err(why) => {
            s.images.error = Some(why);
            return;
        }
    };
    let size = s.images.shape.size(&active_sizes(s));
    s.images.drawing = true;
    s.images.error = None;
    crate::call(s, move |api| api.generate(&prompt, size.as_deref(), seed, steps, negative.as_deref()), |s, result| {
        s.images.drawing = false;
        match result {
            Ok(row) => {
                s.images.gallery.insert(0, row);
                load_thumbs(s);
            }
            Err(why) => s.images.error = Some(why),
        }
    });
}

fn install(s: &mut State, model: &str) {
    if s.images.installing.is_some() {
        return;
    }
    s.images.installing = Some((model.to_owned(), 0, 0));
    s.images.error = None;
    let Some(handle) = s.handle.clone() else { return };
    let model = model.to_owned();
    crate::call(s, move |api| {
        let id = model.clone();
        api.install_model(&model, |done, total| {
            let id = id.clone();
            handle.update(move |s, _| s.images.installing = Some((id, done, total)));
        })
    }, |s, result| {
        s.images.installing = None;
        if let Err(why) = result {
            s.images.error = Some(why);
        }
        refresh(s);
    });
}

fn choose(s: &mut State, model: &str) {
    let model = model.to_owned();
    crate::call(s, move |api| api.choose(&model), |s, result| {
        if let Err(why) = result {
            s.images.error = Some(why);
        }
        refresh(s);
    });
}

// -------------------------------------------------------------------------------------------------
// View

fn text_of<'a>(v: &'a Value, key: &str) -> &'a str {
    v.get(key).and_then(Value::as_str).unwrap_or("")
}

fn gib(bytes: u64) -> String {
    format!("{:.1} GB", bytes as f64 / 1e9)
}

fn configured_server(status: Option<&Value>) -> bool {
    status.and_then(|value| value.get("engine"))
        .and_then(|engine| engine.get("source"))
        .and_then(Value::as_str) == Some("server")
}

fn can_draw_available(status: Option<&Value>, drawing: bool, prompt: &str) -> bool {
    if drawing || prompt.trim().is_empty() {
        return false;
    }
    let ready = status.and_then(|value| value.get("engine"))
        .and_then(|engine| engine.get("ready"))
        .and_then(Value::as_bool).unwrap_or(false);
    let active = status.map(|value| text_of(value, "active")).unwrap_or("");
    ready && (!active.is_empty() || configured_server(status))
}

fn privacy_copy(status: Option<&Value>) -> &'static str {
    if configured_server(status) {
        "Images are sent to your configured image server. It may be on another computer, so prompts and pictures may leave this one."
    } else if status.is_some() {
        "Pictures are generated on this computer. Prompts and pictures stay local."
    } else {
        "Checking the image backend and what this computer can run…"
    }
}

fn active_sizes(s: &State) -> Vec<String> {
    let Some(status) = &s.images.status else { return Vec::new() };
    let active = text_of(status, "active");
    status.get("models").and_then(Value::as_array).into_iter().flatten()
        .find(|m| text_of(m, "id") == active)
        .and_then(|m| m.get("sizes")).and_then(Value::as_array)
        .map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect())
        .unwrap_or_default()
}

pub fn view(s: &State) -> El {
    let page = col().key("images-page").w_full().max_w(1240.0).gap(36.0).px(40.0).pt(28.0).pb(64.0)
        .child(hero(s))
        .child(composer(s))
        .child(models(s))
        .child(gallery(s));
    let scroller = col().key("images-scroll").w_full().h_full().items_center().fill(c(CANVAS))
        .scroll(ScrollSpec { stick_bottom: false })
        .child(page);
    let mut stack = el().w_full().h_full().child(scroller);
    if let Some(name) = &s.images.open {
        stack = stack.child(viewer(s, name));
    }
    stack
}

fn chip(label: String) -> El {
    row().h(30.0).px(12.0).center_y().radius(15.0).fill(ca(0x000000, 0.3)).backdrop_blur(12.0)
        .border(1.0, ca(0xffffff, 0.14))
        .child(ta(label, 12.5, 560.0, 0xffffff, 0.9))
}

fn hero(s: &State) -> El {
    let h = 260.0;
    let mut chips = row().gap(8.0).flex_wrap();
    if let Some(hw) = s.images.status.as_ref().and_then(|v| v.get("hardware")) {
        let gpu = text_of(hw, "gpu");
        chips = chips.child(chip(if gpu.is_empty() { "No graphics card found".into() } else { gpu.to_owned() }));
        if let Some(vram) = hw.get("vram_bytes").and_then(Value::as_u64) {
            chips = chips.child(chip(format!("{} graphics memory", gib(vram))));
        }
        if let Some(ram) = hw.get("ram_bytes").and_then(Value::as_u64) {
            chips = chips.child(chip(format!("{} memory", gib(ram))));
        }
    } else {
        chips = chips.child(chip("Checking this computer…".into()));
    }
    let copy = col().gap(12.0).items_start().max_w(640.0)
        .child(row().h(26.0).px(11.0).center_y().radius(13.0).fill(ca(0xffffff, 0.12)).border(1.0, ca(0xffffff, 0.14))
            .child(ta("KOVA IMAGES", 11.0, 650.0, 0xffffff, 0.92)))
        .child(t("Draw anything, right here", 40.0, 680.0, 0xffffff))
        .child(ta(privacy_copy(s.images.status.as_ref()), 15.5, 430.0, 0xffffff, 0.8).max_w(560.0).wrap())
        .child(chips.mt(6.0));
    let frame = el().key("images-hero").w_full().h(h).radius(28.0).clip_rounded(28.0)
        .child(fx(MESH, [7.0, 0.14, 5.0, 0.16]).absolute(0.0, 0.0).w_full().h(h).radius(28.0))
        .child(fx(GRAIN, [0.06, 0.0, 0.0, 0.0]).absolute(0.0, 0.0).w_full().h(h).radius(28.0))
        .child(el().absolute(0.0, 0.0).w_full().h(h)
            .linear_gradient(90.0, [(0.0, ca(0x06040d, 0.75)), (0.6, ca(0x06040d, 0.2)), (1.0, ca(0x06040d, 0.0))]))
        .child(copy.absolute(48.0, 40.0))
        .border(1.0, ca(0xffffff, 0.08));
    lift(frame, 1.4)
}

fn composer(s: &State) -> El {
    let status = s.images.status.as_ref();
    let active = status.map(|v| text_of(v, "active")).unwrap_or("");
    let server_backend = configured_server(status);
    let can_draw = can_draw_available(status, s.images.drawing, &s.images.prompt.text);
    let input = text_input(&s.images.prompt, TextStyle::new(17.0, 450.0)).key("images-prompt")
        .label("Describe the picture")
        .placeholder("A lighthouse on a cliff at dusk, in soft watercolour…", c(FAINT))
        .color(c(TEXT)).grow(1.0)
        .on_edit(|s: &mut State| &mut s.images.prompt)
        .on_submit(|s: &mut State, _| generate(s));
    let mut shapes = row().gap(6.0);
    let sizes = active_sizes(s);
    for shape in [Shape::Square, Shape::Portrait, Shape::Landscape] {
        if !sizes.is_empty() && shape.size(&sizes).is_none() {
            continue;
        }
        let on = s.images.shape == shape;
        shapes = shapes.child(row().key(format!("shape-{}", shape.label())).h(32.0).px(12.0).center_y().radius(10.0)
            .fill(if on { ca(0xffffff, 0.12) } else { ca(0xffffff, 0.0) })
            .border(1.0, if on { ca(0xffffff, 0.18) } else { hair() })
            .hover_fill(ca(0xffffff, 0.08)).press_scale(0.96).role("radio").checked(on).label(shape.label()).focusable(true)
            .on_press(move |s: &mut State| s.images.shape = shape)
            .child(t(shape.label(), 12.5, 560.0, if on { TEXT } else { MUTED })));
    }
    let button = row().key("images-draw").h(44.0).px(22.0).gap(8.0).center().radius(22.0)
        .fill(if can_draw { c(TEXT) } else { ca(0xffffff, 0.08) })
        .hover_fill(if can_draw { c(0xffffff) } else { ca(0xffffff, 0.08) })
        .press_scale(0.96).role("button").label("Draw").focusable(can_draw)
        .on_press(|s: &mut State| generate(s))
        .child(t(if s.images.drawing { "Drawing…" } else { "Draw" }, 14.0, 650.0, if can_draw { CANVAS } else { FAINT }));
    let note = if server_backend {
        "Using the configured image server. It may be remote; prompts and pictures are sent to that endpoint.".to_string()
    } else if active.is_empty() {
        "Pick a local model below to start drawing.".to_string()
    } else if !can_draw_available(status, false, "ready") {
        status.and_then(|v| v.get("engine")).map(|e| text_of(e, "help").to_owned()).unwrap_or_default()
    } else {
        format!("Drawing locally with {}. Press Enter to draw.", model_name(s, active))
    };
    let advanced_toggle = row().key("images-advanced-toggle").h(30.0).px(10.0).center_y().radius(9.0)
        .hover_fill(ca(0xffffff, 0.05)).press_scale(0.98).role("button").label("Advanced generation settings").focusable(true)
        .on_press(|s: &mut State| s.images.advanced = !s.images.advanced)
        .child(t(if s.images.advanced { "Hide advanced settings" } else { "Advanced settings" }, 12.5, 560.0, MUTED));
    let mut card = col().key("composer").w_full().gap(14.0).padding(18.0).radius(22.0).fill(c(SURFACE)).border(1.0, hair())
        .child(row().w_full().min_h(52.0).px(6.0).center_y().child(input))
        .child(row().w_full().center_y().gap(12.0).child(shapes).child(spacer())
            .child(t(note, 12.5, 480.0, FAINT).max_w(520.0).wrap())
            .child(button));
    if !server_backend {
        card = card.child(advanced_toggle);
    }
    if s.images.advanced && !server_backend {
        let negative = text_input(&s.images.negative, TextStyle::new(13.0, 430.0)).key("images-negative")
            .label("Negative prompt").placeholder("Things to avoid (optional)", c(FAINT))
            .color(c(TEXT)).grow(1.0)
            .on_edit(|s: &mut State| &mut s.images.negative);
        let seed = text_input(&s.images.seed, TextStyle::new(13.0, 430.0)).key("images-seed")
            .label("Seed").placeholder("Random", c(FAINT))
            .color(c(TEXT)).grow(1.0)
            .on_edit(|s: &mut State| &mut s.images.seed);
        let steps = text_input(&s.images.steps, TextStyle::new(13.0, 430.0)).key("images-steps")
            .label("Steps").placeholder("Model default", c(FAINT))
            .color(c(TEXT)).grow(1.0)
            .on_edit(|s: &mut State| &mut s.images.steps);
        card = card
            .child(col().w_full().gap(8.0)
                .child(ta("Fine-tune the local generation. Leave fields blank to use the model defaults.", 12.0, 430.0, MUTED, 1.0))
                .child(negative)
                .child(row().w_full().gap(12.0).child(seed).child(steps)));
    }
    if let Some(why) = &s.images.error {
        card = card.child(t(why.clone(), 13.0, 520.0, DANGER).w_full().wrap());
    }
    sheen(lift(card, 1.0))
}

fn model_name(s: &State, id: &str) -> String {
    s.images.status.as_ref().and_then(|v| v.get("models")).and_then(Value::as_array).into_iter().flatten()
        .find(|m| text_of(m, "id") == id).map(|m| text_of(m, "name").to_owned()).unwrap_or_else(|| id.to_owned())
}

fn models(s: &State) -> El {
    let Some(status) = &s.images.status else {
        return col().w_full().h(120.0).center().child(t("Checking what this computer can run…", 14.0, 500.0, MUTED));
    };
    let recommended = text_of(status, "recommended");
    let active = text_of(status, "active");
    let mut grid = el().w_full().auto_fill_columns(260.0).gap(18.0);
    for (i, model) in status.get("models").and_then(Value::as_array).into_iter().flatten().enumerate() {
        grid = grid.child(model_card(s, model, i, text_of(model, "id") == recommended, text_of(model, "id") == active));
    }
    let subtitle = if configured_server(Some(status)) {
        "A configured image server is active. Local models below are not used until that server setting is cleared."
    } else {
        "Rated against your graphics card, memory and disk. The recommended one is the best that fits."
    };
    col().w_full().gap(16.0)
        .child(col().gap(4.0)
            .child(t("Models for this computer", 22.0, 660.0, TEXT))
            .child(t(subtitle, 14.0, 430.0, MUTED).w_full().wrap()))
        .child(grid)
}

fn model_card(s: &State, model: &Value, index: usize, recommended: bool, active: bool) -> El {
    let id = text_of(model, "id").to_owned();
    let rating = text_of(model, "rating");
    let installed = model.get("installed").and_then(Value::as_bool).unwrap_or(false);
    let fits = rating != "too-big";
    let downloading = s.images.installing.as_ref().filter(|(m, _, _)| *m == id);
    let (badge, badge_color) = if recommended {
        ("Recommended", ACCENT)
    } else if rating == "fits-comfortably" {
        ("Fits well", SUCCESS)
    } else if rating == "fits-tightly" {
        ("Fits, just", 0xe0b341)
    } else {
        ("Too big for this PC", FAINT)
    };
    let cover_h = 96.0;
    let cover = el().w_full().h(cover_h).clip_rounded(18.0)
        .child(fx(GRAIN_GRADIENT, [[3.0, 4.0, 1.0, 2.0][index % 4], 0.0, 0.0, 0.0]).absolute(0.0, 0.0).w_full().h(cover_h))
        .child(el().absolute(0.0, 0.0).w_full().h(cover_h).fill(ca(0x000000, if fits { 0.1 } else { 0.55 })))
        .child(row().absolute(14.0, 14.0).h(24.0).px(10.0).gap(6.0).center_y().radius(12.0)
            .fill(ca(0x000000, 0.4)).backdrop_blur(12.0).border(1.0, ca(0xffffff, 0.14))
            .child(el().size(6.0, 6.0).radius(3.0).fill(c(badge_color)))
            .child(ta(badge, 11.5, 600.0, 0xffffff, 0.95)));
    let action: El = if let Some((_, done, total)) = downloading {
        let frac = if *total > 0 { *done as f32 / *total as f32 } else { 0.0 };
        col().w_full().gap(6.0)
            .child(el().w_full().h(6.0).radius(3.0).fill(ca(0xffffff, 0.08))
                .child(el().w_frac(frac.max(0.02)).h(6.0).radius(3.0).fill(c(ACCENT))))
            .child(t(format!("Downloading and verifying… {}%", (frac * 100.0) as u32), 12.0, 520.0, MUTED))
    } else if active {
        row().gap(6.0).center_y().child(el().size(7.0, 7.0).radius(3.5).fill(c(SUCCESS))).child(t("Drawing with this", 12.5, 600.0, SUCCESS))
    } else if installed {
        let id = id.clone();
        pill_button("Use", false).key(format!("use-{id}")).on_press(move |s: &mut State| choose(s, &id))
    } else if fits {
        let id = id.clone();
        pill_button(&format!("Download {}", gib(model.get("download_bytes").and_then(Value::as_u64).unwrap_or(0))), recommended)
            .key(format!("get-{id}")).on_press(move |s: &mut State| install(s, &id))
    } else {
        t(text_of(model, "reason").to_owned(), 12.0, 480.0, FAINT).w_full().wrap()
    };
    let body = col().w_full().padding(16.0).gap(6.0)
        .child(t(text_of(model, "name").to_owned(), 15.5, 640.0, if fits { TEXT } else { MUTED }))
        .child(t(text_of(model, "about").to_owned(), 13.0, 430.0, MUTED).w_full().wrap().max_lines(2).h(36.0))
        .child(t(format!("{} · {}", gib(model.get("download_bytes").and_then(Value::as_u64).unwrap_or(0)), text_of(model, "license")),
                 12.0, 500.0, FAINT))
        .child(el().h(8.0))
        .child(action);
    let card = sheen(col().key(format!("model-{id}")).w_full().radius(18.0).fill(c(SURFACE))
        .border(1.0, if recommended { ca(0x6d9cfe, 0.45) } else { hair() })
        .child(cover).child(body));
    let card = lift(card, if recommended { 1.4 } else { 0.8 });
    if recommended {
        el().w_full().child(fx(GLOW, [0.0, 0.4, 22.0, 0.0]).absolute(0.0, 0.0).w_full().h_full().radius(18.0).effect_bleed(50.0)).child(card)
    } else {
        card
    }
}

fn pill_button(label: &str, strong: bool) -> El {
    row().h(36.0).px(18.0).center().radius(18.0)
        .fill(if strong { c(TEXT) } else { ca(0xffffff, 0.08) })
        .hover_fill(if strong { c(0xffffff) } else { ca(0xffffff, 0.12) })
        .press_scale(0.96).role("button").label(label).focusable(true)
        .child(t(label, 13.0, 650.0, if strong { CANVAS } else { TEXT }))
}

fn gallery(s: &State) -> El {
    let mut grid = el().w_full().auto_fill_columns(220.0).gap(16.0);
    if s.images.drawing {
        grid = grid.child(col().key("tile-drawing").w_full().gap(8.0)
            .child(el().w_full().aspect_ratio(1.0).radius(18.0).clip_rounded(18.0)
                .child(fx(MESH, [4.0, 0.6, 9.0, 0.3]).absolute(0.0, 0.0).w_full().h_full())
                .child(fx(SHIMMER, [0.5, 1.4, 0.35, 0.0]).absolute(0.0, 0.0).w_full().h_full())
                .child(col().w_full().h_full().center().child(ta("Drawing…", 15.0, 620.0, 0xffffff, 0.92))))
            .child(t(s.images.prompt.text.trim().to_owned(), 12.5, 450.0, MUTED).w_full().max_lines(2)));
    }
    for row_ in &s.images.gallery {
        let name = text_of(row_, "name").to_owned();
        let open = name.clone();
        let picture = match s.images.thumbs.get(&name) {
            Some(pixels) => el().w_full().h_full().pixels_fit(pixels, SurfaceFit::Fill),
            None => el().w_full().h_full().fill(c(RAISED)),
        };
        grid = grid.child(col().key(format!("tile-{name}")).w_full().gap(8.0)
            .child(lift(el().w_full().aspect_ratio(1.0).radius(18.0).clip_rounded(18.0).border(1.0, hair())
                .child(picture)
                .hover_border(ca(0xffffff, 0.3)).press_scale(0.98)
                .role("button").label(text_of(row_, "prompt").to_owned()).focusable(true)
                .on_press(move |s: &mut State| open_image(s, &open)), 0.8))
            .child(t(text_of(row_, "prompt").to_owned(), 12.5, 450.0, MUTED).w_full().wrap().max_lines(2)));
    }
    let mut section = col().w_full().gap(16.0).child(t("Your pictures", 22.0, 660.0, TEXT));
    if s.images.gallery.is_empty() && !s.images.drawing {
        section = section.child(col().w_full().h(200.0).center().gap(8.0).radius(22.0).fill(c(SURFACE)).border(1.0, hair())
            .child(t("Nothing drawn yet", 17.0, 620.0, TEXT))
            .child(t("Describe a picture above, or ask for one in any chat with /imagine.", 13.5, 430.0, MUTED)));
    } else {
        section = section.child(grid);
    }
    section
}

fn viewer(s: &State, name: &str) -> El {
    let row_ = s.images.gallery.iter().find(|r| text_of(r, "name") == name);
    let full_image = s.images.full_image.as_ref()
        .filter(|(loaded, _)| loaded.as_str() == name)
        .map(|(_, pixels)| pixels);
    let picture_pixels = full_image.or_else(|| s.images.thumbs.get(name));
    let picture = match picture_pixels {
        Some(pixels) => el().size(640.0, 640.0).radius(20.0).clip_rounded(20.0).pixels_fit(pixels, SurfaceFit::Fit),
        None => el().size(640.0, 640.0).radius(20.0).fill(c(RAISED)),
    };
    let mut info = col().w(300.0).gap(12.0)
        .child(t(row_.map(|r| text_of(r, "prompt")).unwrap_or("").to_owned(), 16.0, 520.0, TEXT).w_full().wrap());
    if let Some(r) = row_ {
        let num = |k: &str| r.get(k).and_then(Value::as_u64).map(|v| v.to_string()).unwrap_or_default();
        info = info.child(col().gap(6.0)
            .child(t(format!("{} × {}", num("width"), num("height")), 13.0, 500.0, MUTED))
            .child(t(format!("Model: {}", model_name(s, text_of(r, "model"))), 13.0, 500.0, MUTED))
            .child(t(format!("Seed: {}", num("seed")), 13.0, 500.0, MUTED))
            .child(t(format!("Saved in Kova Files/Images/{name}"), 12.0, 480.0, FAINT).w_full().wrap()));
    }
    if s.images.loading_full_image.as_deref() == Some(name) {
        info = info.child(t("Loading the original image…", 12.5, 500.0, MUTED));
    }
    if let Some(error) = &s.images.full_image_error {
        info = info.child(t(error.clone(), 12.5, 500.0, FAINT).w_full().wrap());
    }
    let panel = lift(row().key("viewer").gap(28.0).padding(24.0).radius(28.0).fill(c(SURFACE)).border(1.0, ca(0xffffff, 0.1))
        .child(picture).child(info), 2.4)
        .modal(true, |s: &mut State| {
            s.images.open = None;
            s.images.full_image = None;
            s.images.full_image_error = None;
        });
    el().key("viewer-backdrop").absolute(0.0, 0.0).w_full().h_full().center()
        .fill(ca(0x000000, 0.6)).backdrop_blur(18.0)
        .child(panel)
}

#[cfg(test)]
mod backend_tests {
    use super::{can_draw_available, configured_server, privacy_copy};
    use serde_json::json;

    #[test]
    fn configured_server_can_draw_without_a_local_model() {
        let status = json!({
            "active": null,
            "engine": {"ready": true, "source": "server"}
        });
        assert!(configured_server(Some(&status)));
        assert!(can_draw_available(Some(&status), false, "a fox in a forest"));
        assert!(!can_draw_available(Some(&status), false, "   "));
        assert!(!can_draw_available(Some(&status), true, "a fox in a forest"));
    }

    #[test]
    fn local_generation_still_requires_an_active_model() {
        let no_model = json!({"active": null, "engine": {"ready": true, "source": "managed"}});
        let active = json!({"active": "sd15", "engine": {"ready": true, "source": "managed"}});
        let unavailable = json!({"active": "sd15", "engine": {"ready": false, "source": "managed"}});
        assert!(!can_draw_available(Some(&no_model), false, "fox"));
        assert!(can_draw_available(Some(&active), false, "fox"));
        assert!(!can_draw_available(Some(&unavailable), false, "fox"));
    }

    #[test]
    fn privacy_copy_reflects_the_selected_backend() {
        let remote = json!({"engine": {"source": "server"}});
        let local = json!({"engine": {"source": "managed"}});
        assert!(privacy_copy(Some(&remote)).contains("may leave"));
        assert!(privacy_copy(Some(&local)).contains("stay local"));
        assert!(privacy_copy(None).contains("Checking"));
    }
}


#[cfg(test)]
mod advanced_options_tests {
    use super::{generation_options, Images};
    use rune::TextEdit;

    #[test]
    fn blank_fields_leave_engine_defaults_untouched() {
        let images = Images::default();
        assert_eq!(generation_options(&images).unwrap(), (None, None, None));
    }

    #[test]
    fn zero_seed_and_valid_steps_are_preserved() {
        let mut images = Images::default();
        images.seed = TextEdit::new("0");
        images.steps = TextEdit::new("60");
        images.negative = TextEdit::new("blurry, distorted text");
        assert_eq!(generation_options(&images).unwrap(),
                   (Some(0), Some(60), Some("blurry, distorted text".into())));
    }

    #[test]
    fn invalid_seed_and_steps_are_refused() {
        let mut images = Images::default();
        images.seed = TextEdit::new("2147483648");
        assert!(generation_options(&images).unwrap_err().contains("Seed"));
        images.seed = TextEdit::new("");
        images.steps = TextEdit::new("0");
        assert!(generation_options(&images).unwrap_err().contains("Steps"));
    }

    #[test]
    fn configured_server_does_not_offer_local_engine_settings() {
        let local = serde_json::json!({"engine": {"ready": true, "source": "managed"}});
        let remote = serde_json::json!({"engine": {"ready": true, "source": "server"}});
        assert!(!super::configured_server(Some(&local)));
        assert!(super::configured_server(Some(&remote)));
        assert!(!super::configured_server(None));
    }

    #[test]
    fn negative_prompt_is_bounded_by_characters() {
        let mut images = Images::default();
        images.negative = TextEdit::new("é".repeat(2_001));
        assert!(generation_options(&images).unwrap_err().contains("negative prompt"));
    }
}



#[cfg(test)]
mod thumbnail_batch_tests {
    use std::collections::HashSet;

    use serde_json::json;

    use super::{image_dimensions_supported, next_thumbnail_batch};


    fn rgba_png(width: u32, height: u32) -> Vec<u8> {
        let mut bytes = Vec::new();
        let mut pixels = Vec::with_capacity((width * height * 4) as usize);
        for y in 0..height {
            for x in 0..width {
                pixels.extend_from_slice(&[x as u8, y as u8, x.wrapping_add(y) as u8, 255]);
            }
        }
        {
            let mut encoder = png::Encoder::new(&mut bytes, width, height);
            encoder.set_color(png::ColorType::Rgba);
            encoder.set_depth(png::BitDepth::Eight);
            let mut writer = encoder.write_header().unwrap();
            writer.write_image_data(&pixels).unwrap();
        }
        bytes
    }

    fn png_crc32(data: &[u8]) -> u32 {
        let mut crc = 0xffff_ffffu32;
        for byte in data {
            crc ^= u32::from(*byte);
            for _ in 0..8 {
                crc = if crc & 1 == 1 { (crc >> 1) ^ 0xedb8_8320 } else { crc >> 1 };
            }
        }
        !crc
    }

    #[test]
    fn gallery_decode_streams_to_a_fixed_preview_size() {
        let png = rgba_png(512, 384);
        let (width, height, rgba) = super::decode(&png).unwrap();
        assert_eq!((width, height), (256, 192));
        assert_eq!(rgba.len(), 256 * 192 * 4);
        assert_eq!(&rgba[0..4], &[0, 0, 0, 255]);
        assert_eq!(&rgba[4..8], &[2, 0, 2, 255]);
        assert_eq!(&rgba[(256 * 4)..(256 * 4 + 4)], &[0, 2, 2, 255]);
        assert!(rgba.len() <= super::MAX_THUMBNAIL_BYTES);
    }

    #[test]
    fn opening_a_gallery_item_decodes_original_resolution() {
        let png = rgba_png(320, 180);
        let (width, height, rgba) = super::decode_full(&png).unwrap();
        assert_eq!((width, height), (320, 180));
        assert_eq!(rgba.len(), 320 * 180 * 4);
        assert_eq!(&rgba[0..4], &[0, 0, 0, 255]);
        let last = &rgba[(320 * 180 - 1) * 4..];
        assert_eq!(last, &[63, 179, 242, 255]);
    }

    #[test]
    fn malformed_png_headers_fail_closed_without_panicking() {
        let mut invalid_signature = rgba_png(2, 2);
        invalid_signature[0] = 0;
        assert!(super::decode(&invalid_signature).is_none());
        assert!(super::decode_full(&invalid_signature).is_none());

        let truncated = b"\\x89PNG\\r\\n\\x1a\\n";
        assert!(super::decode(truncated).is_none());
        assert!(super::decode_full(truncated).is_none());

        let mut invalid_chunk_type = rgba_png(2, 2);
        invalid_chunk_type[12] = b'J';
        assert!(super::decode(&invalid_chunk_type).is_none());
    }

    #[test]
    fn huge_ihdr_is_rejected_before_full_frame_decode() {
        let mut png = rgba_png(1, 1);
        png[16..20].copy_from_slice(&u32::MAX.to_be_bytes());
        let crc = png_crc32(&png[12..29]);
        png[29..33].copy_from_slice(&crc.to_be_bytes());
        assert!(super::decode(&png).is_none());
        assert!(super::decode_full(&png).is_none());
    }

    #[test]
    fn full_size_viewer_has_an_explicit_pixel_budget() {
        assert_eq!(super::MAX_THUMBNAIL_BYTES, 256 * 256 * 4);
        assert_eq!(super::MAX_DECODE_BYTES, 8 * 1024 * 1024);
        assert_eq!(super::MAX_FULL_IMAGE_BYTES, 80 * 1024 * 1024);
        assert!(super::full_image_dimensions_supported(4096, 4096));
        assert!(!super::full_image_dimensions_supported(8192, 8192));
    }

    #[test]
    fn concurrent_thumbnail_workers_share_the_serialized_decoder() {
        use std::sync::Arc;
        use std::thread;

        let bytes = Arc::new(rgba_png(640, 480));
        let workers: Vec<_> = (0..24).map(|_| {
            let bytes = Arc::clone(&bytes);
            thread::spawn(move || {
                let (width, height, pixels) = super::decode(&bytes).unwrap();
                (width, height, pixels.len())
            })
        }).collect();

        for worker in workers {
            assert_eq!(worker.join().unwrap(), (214, 160, 214 * 160 * 4));
        }
    }

    #[test]
    fn png_dimensions_match_the_server_image_limits_before_allocation() {
        assert!(image_dimensions_supported(8_192, 4_882));
        assert!(image_dimensions_supported(1, 1));
        assert!(!image_dimensions_supported(0, 1));
        assert!(!image_dimensions_supported(1, 0));
        assert!(!image_dimensions_supported(8_193, 1));
        assert!(!image_dimensions_supported(8_192, 8_192));
        assert!(!image_dimensions_supported(u32::MAX, u32::MAX));
    }

    #[test]
    fn gallery_thumbnails_load_in_sequential_batches_of_twenty_four() {
        let gallery: Vec<_> = (0..35).map(|i| json!({"name": format!("image-{i}.png")})).collect();
        let loaded: HashSet<String> = ["image-0.png", "image-2.png"].into_iter().map(str::to_owned).collect();
        let loading = HashSet::new();
        let failed = HashSet::new();

        let first = next_thumbnail_batch(&gallery, &loaded, &loading, &failed);
        assert_eq!(first.len(), 24);
        assert!(!first.contains(&"image-0.png".to_owned()));
        assert!(!first.contains(&"image-2.png".to_owned()));

        let pending: HashSet<String> = first.iter().cloned().collect();
        assert!(next_thumbnail_batch(&gallery, &loaded, &pending, &failed).is_empty());

        let mut loaded = loaded;
        loaded.extend(first);
        let second = next_thumbnail_batch(&gallery, &loaded, &HashSet::new(), &failed);
        assert_eq!(second.len(), 9);
        assert!(second.iter().all(|name| !loaded.contains(name)));
    }

    #[test]
    fn failed_thumbnails_are_skipped_until_the_gallery_is_refreshed() {
        let gallery: Vec<_> = (0..30).map(|i| json!({"name": format!("image-{i}.png")})).collect();
        let loaded = HashSet::new();
        let loading = HashSet::new();
        let failed: HashSet<String> = ["image-0.png".to_owned()].into_iter().collect();

        let batch = next_thumbnail_batch(&gallery, &loaded, &loading, &failed);
        assert_eq!(batch.len(), 24);
        assert!(!batch.contains(&"image-0.png".to_owned()));
    }
}
