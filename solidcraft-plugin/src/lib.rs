//! Blender Handoff: gives each wooden board in the design SolidCraft's own wood texture maps,
//! with the grain along the board, in a render setup, then exports that as a .usdz that Blender
//! opens with the textures on. Plain Rust that turns app replies into app commands, so
//! `cargo test` covers it; only `guest` touches the wasm bindings.

use serde_json::{json, Value};

pub type Run<'a> = dyn FnMut(&str, Value) -> Result<Value, String> + 'a;

/// The surfaces SolidCraft has built in that suit sheet goods and timber.
pub const LOOKS: [(&str, &str); 8] = [
    ("birch", "SURF-030"),
    ("oak", "SURF-027"),
    ("walnut", "SURF-028"),
    ("beech", "SURF-029"),
    ("mdf", "SURF-032"),
    ("white", "SURF-013"),
    ("cork", "SURF-026"),
    ("none", ""),
];

/// The surface id of a look chosen in the dialog ("none": leave the body as it is).
pub fn surface_of(look: &str) -> Option<&'static str> {
    LOOKS.iter().find(|l| l.0 == look).map(|l| l.1).filter(|s| !s.is_empty())
}

/// Which dialog field gives a material its look: Woodwork's own names first, then words in
/// a shop's own names (3/4 ACX Plywood, Maple veneer, ...). None: not a board (hardware, glass).
pub fn field_of(material: &str) -> Option<&'static str> {
    let m = material.to_lowercase();
    let has = |w: &[&str]| w.iter().any(|w| m.contains(w));
    if has(&["glass", "steel", "alumin", "brass", "rubber", "abs", "plastic", "default"]) {
        None
    } else if has(&["melamine", "white", "paint", "lacquer"]) {
        Some("melamine")
    } else if has(&["mdf", "hdf", "particle", "chipboard"]) {
        Some("mdf")
    } else if has(&["oak"]) {
        Some("oak")
    } else if has(&["softwood", "pine", "spruce", "fir"]) {
        Some("softwood")
    } else if has(&["hardwood", "walnut", "cherry", "maple", "beech", "ash", "poplar", "timber"]) {
        Some("hardwood")
    } else if has(&["ply", "birch", "veneer", "acx", "board"]) {
        Some("plywood")
    } else {
        None
    }
}

/// The plane to project the maps on (SolidCraft's world planes) and the turn about its normal
/// that runs the grain along the board. Unturned, a wood map's grain (its v) runs along Y on
/// `xy`, Z on `yz` and X on `zx`; a quarter turn moves it to X, Y and Z.
/// `size` is the board's extent along X, Y, Z; `upright`: grain vertical on a board that stands.
pub fn plane_and_turn(size: [f64; 3], upright: bool) -> (&'static str, f64) {
    let thin = (0..3).min_by(|&a, &b| size[a].total_cmp(&size[b])).unwrap();
    // the two axes of the face, the first one the grain runs along unturned
    let (plane, along, other) = match thin {
        2 => ("xy", 1, 0),
        0 => ("yz", 2, 1),
        _ => ("zx", 0, 2),
    };
    let grain = if upright && thin != 2 {
        2
    } else if size[other] > size[along] {
        other
    } else {
        along
    };
    (plane, if grain == along { 0.0 } else { std::f64::consts::FRAC_PI_2 })
}

pub fn execute(entry: &str, params: &Value, run: &mut Run) -> Result<Value, String> {
    match entry {
        "textures" => textures(params, run),
        "export" => export(params, run),
        other => Err(format!("no entry `{other}`")),
    }
}

fn text<'a>(params: &'a Value, key: &str, default: &'a str) -> &'a str {
    params[key].as_str().filter(|s| !s.trim().is_empty()).unwrap_or(default)
}

/// One binding per board: the render setup gets SolidCraft's wood maps on each body whose
/// material the dialog gives a look, laid with the grain along the board.
pub fn textures(params: &Value, run: &mut Run) -> Result<Value, String> {
    let setup = text(params, "setup", "Blender").trim().to_string();
    let scale = params["scale"].as_f64().unwrap_or(1.0).clamp(0.1, 10.0);
    let upright = text(params, "grain", "longest") == "upright";
    let scene = run("render.scene", json!({}))?;
    let bodies = scene["bodies"].as_array().cloned().unwrap_or_default();
    if bodies.is_empty() {
        return Err("the design has no bodies to texture".into());
    }
    let names: Vec<Value> = bodies.iter().map(|b| b["name"].clone()).collect();
    let measured = run("inspect.measure", json!({"bodies": names}))?;
    let material = |name: &str| -> String {
        measured["bodies"].as_array().into_iter().flatten()
            .find(|m| m["name"] == name)
            .and_then(|m| m["material"].as_str()).unwrap_or("").to_string()
    };
    // a fresh setup: earlier bindings of this setup go, the path tracer is picked
    run("render.settings.set", json!({"name": setup, "set": {"surfaces": [], "job": {"method": "gpu_path"}}}))?;
    let mut done = Vec::new();
    let mut skipped = Vec::new();
    let mut hardware = Vec::new();
    for b in &bodies {
        let name = b["name"].as_str().unwrap_or("");
        if is_hardware(name) {
            hardware.push(json!(name));
            continue;
        }
        let mat = material(name);
        let look = field_of(&mat).map(|f| text(params, f, default_look(f)));
        let Some(surface) = look.and_then(surface_of) else {
            skipped.push(json!({"body": name, "material": mat}));
            continue;
        };
        let (min, max) = (&b["bounds"]["min"], &b["bounds"]["max"]);
        let size = [0, 1, 2].map(|i| max[i].as_f64().unwrap_or(0.0) - min[i].as_f64().unwrap_or(0.0));
        let (plane, turn) = plane_and_turn(size, upright && !is_drawer_box(name));
        let mut surf = json!({"id": surface, "body_index": b["ordinal"], "body_name": name, "plane": plane, "scale": scale});
        if turn != 0.0 {
            surf["rotation_rad"] = json!(turn);
        }
        run("render.library.surface.bind", json!({"name": setup, "surface": surf, "replace": true}))?;
        done.push(json!({"body": name, "material": mat, "surface": surface, "plane": plane, "turned": turn != 0.0}));
    }
    // hardware: one shared look on every fitting, in the design itself (the export carries it)
    let zinc = text(params, "hardware", "zinc") == "zinc" && !hardware.is_empty();
    if zinc {
        run("appearance.assign", json!({"bodies": hardware, "name": "Zinc", "color": ZINC,
            "opacity": 1, "pbr": {"metallic": 1, "roughness": 0.35, "dielectric_ior": 1.5}}))?;
    }
    Ok(json!({
        "setup": setup,
        "hardware": if zinc { hardware.len() } else { 0 },
        "textured": done.len(),
        "skipped": skipped.len(),
        "message": format!("{} boards textured in render setup \"{setup}\"{}; {} other bodies keep their colour. Export for Blender writes the .usdz.", done.len(), if zinc { format!(", {} hardware bodies zinc", hardware.len()) } else { String::new() }, skipped.len()),
        "boards": done,
        "others": skipped,
    }))
}

/// The zinc of plated hinges, slides and fittings.
pub const ZINC: &str = "#a9aeb4";

/// A side, front or back of a Woodwork drawer or rollout box ("Base Drawer 1 Left", "Base Drawer 2
/// Box front"): its grain always runs lengthwise. The front on show ("Base Drawer 1 Front") is not one.
pub fn is_drawer_box(name: &str) -> bool {
    let name = name.split(" (").next().unwrap_or(name);
    let Some(unit) = [" Left", " Right", " Box front", " Box back"].iter().find_map(|end| name.strip_suffix(end)) else {
        return false;
    };
    let mut words = unit.rsplit(' ');
    let numbered = words.next().is_some_and(|w| w.starts_with(|c: char| c.is_ascii_digit()));
    numbered && matches!(words.next(), Some("Drawer" | "Rollout"))
}

/// A Woodwork fitting: its bodies are named `HW ...`.
pub fn is_hardware(name: &str) -> bool {
    name.starts_with("HW ")
}

pub fn default_look(field: &str) -> &'static str {
    match field {
        "plywood" => "birch",
        "oak" => "oak",
        "hardwood" => "walnut",
        "softwood" => "beech",
        "mdf" => "mdf",
        "melamine" => "white",
        _ => "none",
    }
}

/// A file name the grant takes: plain characters, `.usdz` on the end.
pub fn file_name(name: &str) -> String {
    let base: String = name.trim().trim_end_matches(".usdz").chars()
        .map(|c| if c.is_alphanumeric() || " -_".contains(c) { c } else { '_' }).collect();
    let base = base.trim();
    format!("{}.usdz", if base.is_empty() { "design" } else { base })
}

/// Textures (unless switched off) and the .usdz, written to the folder granted at install.
pub fn export(params: &Value, run: &mut Run) -> Result<Value, String> {
    let mut report = Value::Null;
    if params["textures"].as_bool().unwrap_or(true) {
        report = textures(params, run)?;
    }
    let setup = text(params, "setup", "Blender").trim().to_string();
    let file = file_name(text(params, "file", "design"));
    let reply = run("file.export", json!({
        "path": format!("grant:output/{file}"),
        "format": "usd",
        "purpose": "distribution",
        "render_setup": setup,
        "quality": text(params, "quality", "standard"),
        "overwrite": true,
    }))?;
    Ok(json!({
        "file": reply["path"].clone(),
        "message": format!("Wrote {} for Blender (File > Import > Universal Scene Description).", reply["path"].as_str().unwrap_or(&file)),
        "textures": report,
        "warnings": reply["warnings"].clone(),
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn grain_runs_along_the_board() {
        // a side: thin in X, tall in Z -> yz, grain Z unturned
        assert_eq!(plane_and_turn([18.0, 560.0, 720.0], false), ("yz", 0.0));
        // a bottom: thin in Z, wide in X -> xy turned so the grain runs along X
        assert_eq!(plane_and_turn([564.0, 560.0, 18.0], false).1, std::f64::consts::FRAC_PI_2);
        // a drawer front: thin in Y, long in X -> zx, grain X unturned
        assert_eq!(plane_and_turn([596.0, 18.0, 150.0], false), ("zx", 0.0));
        // the same front with grain vertical on upright boards
        assert_eq!(plane_and_turn([596.0, 18.0, 150.0], true).1, std::f64::consts::FRAC_PI_2);
        // a shelf lies flat, so upright changes nothing
        assert_eq!(plane_and_turn([564.0, 300.0, 18.0], true), plane_and_turn([564.0, 300.0, 18.0], false));
    }

    #[test]
    fn drawer_boxes_keep_their_grain_lengthwise() {
        for part in ["Left", "Right", "Box front", "Box back"] {
            assert!(is_drawer_box(&format!("Base Drawer 1 {part}")));
            assert!(is_drawer_box(&format!("Drawers L Drawer 2.1 {part}")));
            assert!(is_drawer_box(&format!("Base Rollout 1 {part}")));
        }
        for name in ["Base Drawer 1 Front", "Base Drawer 1 Bottom", "Base Side L", "Bench Left", "Base Box back", "Drawer 1"] {
            assert!(!is_drawer_box(name), "{name}");
        }
    }

    #[test]
    fn materials_find_their_look() {
        assert_eq!(field_of("Birch plywood"), Some("plywood"));
        assert_eq!(field_of("3/4 ACX Plywood"), Some("plywood"));
        assert_eq!(field_of("Oak"), Some("oak"));
        assert_eq!(field_of("White melamine"), Some("melamine"));
        assert_eq!(field_of("MDF"), Some("mdf"));
        assert_eq!(field_of("Hardwood timber"), Some("hardwood"));
        assert_eq!(field_of("Glass"), None);
        assert_eq!(field_of("Default"), None);
        assert_eq!(surface_of("none"), None);
        assert_eq!(surface_of("birch"), Some("SURF-030"));
        assert!(is_hardware("HW hinge (Base:1/Door L:1/HW hinge:2)"));
        assert!(!is_hardware("Base Side L"));
    }

    #[test]
    fn file_names_stay_in_the_folder() {
        assert_eq!(file_name("Kitchen ../x"), "Kitchen ___x.usdz");
        assert_eq!(file_name(""), "design.usdz");
        assert_eq!(file_name("Smith job.usdz"), "Smith job.usdz");
    }
}

#[cfg(target_arch = "wasm32")]
mod guest {
    wit_bindgen::generate!({ path: "wit", world: "command-plugin" });
    use craft::plugin::types::{FieldFailure, PluginError};
    struct Plugin;
    fn invalid(reason: String) -> PluginError {
        PluginError::InvalidInput(FieldFailure { field: "params".into(), reason })
    }
    fn run(command: &str, args: serde_json::Value) -> Result<serde_json::Value, String> {
        let reply = craft::plugin::commands::run(command, &args.to_string()).map_err(|e| match e {
            PluginError::CommandFailed(f) => format!("{}: {}", f.command, f.reason),
            other => format!("{command}: {other:?}"),
        })?;
        serde_json::from_str(&reply).map_err(|e| format!("{command}: bad reply: {e}"))
    }
    impl exports::craft::plugin::entry::Guest for Plugin {
        fn execute(entry: String, params: String) -> Result<String, PluginError> {
            let params = serde_json::from_str(&params).map_err(|e| invalid(e.to_string()))?;
            let result = crate::execute(&entry, &params, &mut run).map_err(invalid)?;
            Ok(result.to_string())
        }
    }
    export!(Plugin);
}
