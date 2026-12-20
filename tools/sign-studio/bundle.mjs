import {cleanJoints} from './public/cladding-pattern.js';
export function hasCladdingPattern(s={}){return s.claddingPatternEnabled!==false&&cleanJoints(s.claddingJoints).length>0;}
function patternPrompt(s){if(!hasCladdingPattern(s))return '';const lines=cleanJoints(s.claddingJoints);return `\n\nCUSTOM CLADDING JOINT GUIDE\nThe additional image 05-cladding-pattern.png (pattern reference) contains ${lines.length} cyan joint segments drawn by the user over a photo or previous visualization. Treat ONLY these cyan strokes as the desired panel joint positions and directions. Labels, endpoint handles and colored strokes are guides, not physical objects. Replace the cyan strokes with realistic narrow recessed panel joints in the specified finish and joint gap, following the exact marked endpoints, junctions, spacing and building perspective. Do not leave cyan markings in the finished photograph. These custom joints take priority over any automatic schematic grid, preset layout or panel sizes. Do not add an arbitrary extra grid or invent panel divisions in the marked region. Maintain openings and foreground occlusion; do not draw joints across glass, doors or leaves. Unmarked areas remain unchanged unless cladding is requested in the written design. If the guide uses a previous visualization, use it for joint placement only; the original location photograph remains authoritative for existing architecture and the supplied source artwork remains authoritative for the sign. These are visual placement instructions, not calibrated fabrication dimensions.\nJoint endpoints in percent of the whole reference image, measured from the top-left (x,y):\n${lines.map(([a,b],i)=>`J${i+1}: (${(a[0]*100).toFixed(2)}, ${(a[1]*100).toFixed(2)}) to (${(b[0]*100).toFixed(2)}, ${(b[1]*100).toFixed(2)})`).join('\n')}\n`; }
export function promptFor(p){const s=p.settings||{};if(s.visualizationMode==='facade')return facadePrompt(s);return `Prepare ONLY the photographic background for a source-artwork-locked sign visualization. DO NOT render the new sign, its lettering, logo, colored ribbon, or any new light source. The app will composite the original uploaded artwork over your background after generation, without AI redrawing it.

Use the original location photograph as the edit target. Remove the existing sign, old lettering, old signboard and old sign trim completely. Apply the explicitly requested cladding and location changes below. Return the finished EMPTY installation surface, with no sign, text, logo or sign-shaped glow. Preserve the camera viewpoint and all architecture except the location changes explicitly requested below, including foreground foliage, branches, doors, windows, railings and surroundings. Do not add new spotlights, downlights, LED strips or ceiling fixtures.

${patternPrompt(s)}
LOCATION CHANGES
${s.sceneNotes||'Keep the location as photographed, apart from removing the existing sign and leaving its mounting surface clean.'}
Interpret any request to place or illuminate a new sign as a later app compositing step. Do NOT perform that step in this background image. Existing non-sign fixtures outside the edited area remain unchanged.

REFERENCE SPECIFICATIONS (for the app, not for you to draw):
Construction: ${s.type||'Raised letters'}
Material: ${s.material||'Painted acrylic'}
Nominal width: ${s.width||2000} mm; Depth: ${s.depth||30} mm
Selected sign lighting: ${s.light||'None'}
Sign notes: ${s.notes||'None'}
For Face illuminated or front-LED notes, faces alone emit light in the later composition. NO rear halo, NO backlighting, NO colored glow or light spill on cladding, NO glowing side returns, NO bloom outside the artwork. Do not bake any sign lighting into this background, even for a halo preset; the app handles only explicitly selected halo effects later.

SCENE
Requested scene lighting: ${s.sceneLighting||'Match original photo'}
${/Night|Dusk/i.test(s.sceneLighting||'')?`Convert the scene to ${s.sceneLighting}, with consistent ambient light, sky, reflections and shadows. Night lighting instructions: ${s.nightNotes||'Restrained ambient illumination.'} Sign-specific lighting notes are for the later composition only. Keep the EMPTY cladding neutral, unlit by any future sign.`:'Match the selected scene and original photograph. Night-specific instructions do not apply.'}

Return a photorealistic clean background with the source photograph's camera, crop and aspect ratio. No new sign, no placeholder, no decorative lights, no captions or design annotations.`;}
function facadePrompt(s){return `Create a photorealistic architectural façade cladding visualization of this actual location.

INPUTS
Image 1 (01-placement.png): a tinted selection overlay and schematic grid indicating the primary surface to clad. This is an AREA GUIDE ONLY, not a finished material reference. Remove the tint, guide grid and any handles in the output. The selected quadrilateral describes the wall plane; do not fill window or door openings just because the guide crosses them.
Image 2 (02-location.png): the original photograph, authoritative for camera viewpoint, geometry, openings, surroundings and existing conditions. No sign artwork is required in this mode.

CLADDING DESIGN
Material: ${s.facadeMaterial||'Aluminium composite panels (ACM)'}
Color and finish: ${s.facadeFinish||'Anthracite, matte'}
Approximate preview color: ${s.facadeColor||'#626b73'}; the written finish above takes priority.
Layout: ${s.facadeLayout||'Horizontal grid'}
Nominal module width: ${s.panelWidth||1200} mm
Nominal module height: ${s.panelHeight||600} mm
Joint gap: ${s.jointGap||8} mm
These are design specifications for believable proportions, not verified measurements from the photograph. Apply the panel pattern in the building's perspective, align joints deliberately, and use realistic edges, reveals, fixings and subtle material texture. For battens, interpret the module dimensions and notes as the intended batten arrangement rather than adding a panel grid over them.
Edges, openings and construction details: ${s.facadeDetails||'Preserve all windows, doors, glazing and ventilation openings. Finish the cladding neatly at openings and existing edges.'}

${patternPrompt(s)}
LOCATION CHANGES
${s.sceneNotes||'Apply cladding to the selected surface only. Preserve the rest of the location.'}
Preserve the building's structure, dimensions, opening locations, roofline, neighboring buildings, vehicles and landscaping unless changes are explicitly requested above. Do not invent additional windows, doors or signs. Retain existing signage unless its removal is explicitly requested. Do not generate new sign lettering from unrelated artwork.

LIGHTING
Requested scene: ${s.sceneLighting||'Match original photo'}
${/Night|Dusk/i.test(s.sceneLighting||'')?`Convert the full scene to ${s.sceneLighting}, with consistent sky, ambient light, reflections and shadows. Cladding is not self-illuminated. Do not add light strips, illuminated panels or floodlights unless explicitly requested. Night / dusk lighting instructions: ${s.nightNotes||'Subtle believable ambient illumination. Keep material and panel joints visible without exaggerated glare.'}`:'Keep lighting consistent with the selected scene and original photograph; do not add architectural lighting.'}

OUTPUT
One convincing photograph of the completed façade. Keep the source photograph's framing, camera viewpoint and aspect ratio. No captions, dimension lines, selection tint or schematic grids. Generate the finished image, not just a description. This is a visual proposal, not a fabrication drawing.`;}
function crc32(data){let crc=0xffffffff;for(const b of data){crc^=b;for(let i=0;i<8;i++)crc=(crc>>>1)^((crc&1)?0xedb88320:0);}return(crc^0xffffffff)>>>0;}
// Uncompressed ZIP: no dependencies; ASCII entry names are deliberately fixed.
export function zip(files){const parts=[],central=[];let offset=0;for(const [name,bytes]of files){const data=Buffer.from(bytes),n=Buffer.from(name),crc=crc32(data),local=Buffer.alloc(30);local.writeUInt32LE(0x04034b50);local.writeUInt16LE(20,4);local.writeUInt16LE(33,12);local.writeUInt32LE(crc,14);local.writeUInt32LE(data.length,18);local.writeUInt32LE(data.length,22);local.writeUInt16LE(n.length,26);parts.push(local,n,data);const c=Buffer.alloc(46);c.writeUInt32LE(0x02014b50);c.writeUInt16LE(20,4);c.writeUInt16LE(20,6);c.writeUInt16LE(33,14);c.writeUInt32LE(crc,16);c.writeUInt32LE(data.length,20);c.writeUInt32LE(data.length,24);c.writeUInt16LE(n.length,28);c.writeUInt32LE(offset,42);central.push(c,n);offset+=local.length+n.length+data.length;}const directory=Buffer.concat(central),end=Buffer.alloc(22);end.writeUInt32LE(0x06054b50);end.writeUInt16LE(files.length,8);end.writeUInt16LE(files.length,10);end.writeUInt32LE(directory.length,12);end.writeUInt32LE(offset,16);return Buffer.concat([...parts,directory,end]);}
