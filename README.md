# mida-render

Photoreal studio renders and model clean-up for the Mida (מידה) furniture catalog, run with Blender on GitHub Actions.

- `render/studio.py` renders one catalog model on a warm studio sweep.
- `render/clean.py` removes a floor slab baked under a model, or loose extra furniture next to it, and exports a clean GLB.
