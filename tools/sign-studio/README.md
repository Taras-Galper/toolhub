# Sign Studio for ToolHub

Plan signs and facade cladding on a location photograph. Import outlined SVG or transparent PNG artwork, place it in perspective, draw custom cladding joints, choose materials and illumination, and prepare day/night instructions and reference images for ChatGPT. This package contains source only, with no saved customer projects or generated images.

## Start in ToolHub

Import the ZIP into ToolHub. The ZIP contains one `sign-studio/` folder and its `tool.yaml`. Node.js 22 or later must be installed and available as `node` on Windows 11. There are no npm dependencies, no setup command, no compilation and no API key. ToolHub runs `node server.mjs` inside the tool folder. All inputs are selected in the web UI, so the manifest does not create a separate input form.

The server listens on `0.0.0.0` at the `PORT` environment variable (default `4317`). ToolHub can open its web UI; when starting manually use `http://127.0.0.1:4317/`. Local ToolHub dashboards at localhost or 127.0.0.1 can also embed it. `Start Sign Studio.cmd` is an optional Windows launcher, not required by ToolHub.

## Output locations

Every saved project, prepared reference and exported result goes under `TOOLHUB_OUT`. If it is not set, the default is `out/` inside the tool folder. A relative output path is resolved against the tool folder. Back up this folder to retain work.

- `projects/<id>.json`: saved source photos, sign artwork, design settings and result history.
- `projects/handoffs/<id>/`: frozen placement, location, artwork, optional joint guide and request JSON.
- `projects/chat-handoff.json`: the latest prepared request.
- `results/<id>.png`: imported or composited visualization results.
- `results/<name>-<id>.png`: images made with **Save PNG**.
- `results/Sign-Studio-ChatGPT-<id>.zip`: reference bundles made with **Save ChatGPT files**.

The app prints `Saved <path>` for saved files. Exports are written by the server into this output folder, rather than downloading into the browser Downloads folder. No generated output is included in this source archive.

## Work with ChatGPT

The tool itself makes no OpenAI API or remote image-generation requests. Prepare a project with **Ready for this chat**, then ask the assistant in the desktop chat to generate it. This requires the editor and local files to be accessible to that assistant. Alternatively, use **Save ChatGPT files**, attach its reference images and prompt in your own ChatGPT chat, then import the finished image. Generation is a separate step using the image-generation features available in that chat; ToolHub does not provide an automatic subscription or image-generation integration.

Signage preparation asks AI for an empty installation background, then the editor places the uploaded source artwork directly on it. The placement uses raster resampling and approximate depth/foliage masking, not measured 3D geometry. Full-image AI imports are labeled **AI concept** because lettering has not been verified. Review all visualizations before customer or fabrication approval.

**Cladding pattern** lets you draw, adjust, erase and undo joints over the original photo or a saved visualization snapshot. Enabled joint guides travel with the project preparation and override the schematic panel-grid preset in the prompt. They are visual references, not calibrated fabrication lines. Scene changes and day/dusk/night instructions work in both signage and facade modes.

Illustrator artwork: export a self-contained SVG with text converted to outlines and a tightly fitted artboard; transparent PNG is also supported. Inputs are resized to a maximum 1800 px edge. Basic outlined SVG paths are supported; embedded images, scripts and external references are rejected.

## Desktop helper

With the server running, `node chat-workflow.mjs read` reads the latest prepared request. `node chat-workflow.mjs import HANDOFF_ID IMAGE_PATH` accepts the generated PNG as an explicit file input and attaches it to the originating project. The helper uses only the local server on `PORT` and the supplied file path. Prepared image references remain within the output folder.

## Checks

Run `npm test`. Tests use an isolated folder inside this tool folder as `TOOLHUB_OUT`, start a temporary local server, verify saving/export/handoff behavior, and remove only their own test data. They never contact OpenAI or ChatGPT. Browser UI drawing and source-artwork geometry tests are included as source.
