# GLB Slimmer

Drop .glb models (or a .gltf with its .bin and textures) on the page. It cuts triangles while keeping UV seams,
scales textures down and saves them as WebP, compresses the geometry with meshopt, shows the original and the
result side by side, and saves `<name>_web.glb`.

Everything runs in the browser that opens the page; the server only hands out `index.html`.
Rebuild `index.html` from source with `node build.mjs` in the glb-slimmer source folder.
