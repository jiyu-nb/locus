# Third-Party Licenses

Locus's own source code and documentation are licensed under the **Apache License, Version 2.0** (see [`LICENSE`](LICENSE)).

The repository also incorporates or adapts the following permissively licensed third-party assets and design references:

| Component | Source | License | Notes |
|---|---|---|---|
| Base Model (external, not bundled) | [openbmb/MiniCPM5-2B](https://huggingface.co/openbmb/MiniCPM5-2B) | Apache-2.0 | Referenced by `locus-minicpm5-2b-lora` |
| 10 Cleaned 16:9 `.pptx` Masters (`assets/pptx_templates/lo_*.pptx`) | [LibreOffice Impress Templates](https://www.libreoffice.org/) | MPL-2.0 | Sample slides stripped; masters/layouts kept as separate asset files |
| 12 Code-Driven PPTX Palettes & Linter Design | [HycJack/pptx-deck-kit](https://github.com/HycJack/pptx-deck-kit) | MIT | Adapted into `registry.json` and `pptx_lint.py` |
| Original Aesthetic Palette Inspiration | [zarazhangrui/beautiful-html-templates](https://github.com/zarazhangrui/beautiful-html-templates) | MIT | Inherited via `pptx-deck-kit` |
| Master-Separation Architecture Reference | [hugohe3/ppt-master](https://github.com/hugohe3/ppt-master) | MIT | Architectural reference |

For detailed per-template screening and exclusion notes, see [`assets/pptx_templates/THIRD_PARTY_LICENSES.md`](assets/pptx_templates/THIRD_PARTY_LICENSES.md).
