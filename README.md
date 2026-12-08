<img width="434" height="363" alt="logo_no_background (1)" src="https://github.com/user-attachments/assets/0e6f11dd-0f08-4200-a8de-5823a97c7fdd" />

# ASTER 

## Overview

ASTER (Agentic Science Toolkit for Exoplanet Research) is an agentic toolkit for exoplanet research, built on the Orchestral AI framework but also accessible through other LLM agent harnesses. 

## Installation

```bash
git clone https://github.com/emipanek/aster.git
cd ./aster
pip install -r requirements.txt
```

To use ASTER outside Orchestral (Claude Desktop, Claude Code, Codex, ...), also install it with [toolbase](https://github.com/alexr314/toolbase), a package manager that serves AI agent tools over MCP:

```bash
pip install toolbase        # provides the `tb` command (alias of `toolbase`)
cd ./aster
tb install -e . -a          # install ASTER as an editable toolkit and activate it
```

## Usage

ASTER can be used in three ways. Pick the one that fits your workflow:

| | Interface | Needs |
|---|---|---|
| [1. Claude Desktop](#1-claude-desktop) | Chat app | toolbase, Claude Desktop |
| [2. Terminal harnesses](#2-terminal-harnesses-with-toolbase) | Claude Code, Codex, OpenCode, Antigravity | toolbase, the harness CLI |
| [3. Orchestral](#3-orchestral) | Python / terminal / web UI | Orchestral, API keys in `.env` |

### 1. Claude Desktop

Claude has a FREE offer for scientific teams, please see more information [here](https://claude.com/programs/team-plan-for-scientists).

To use ASTER through Claude Desktop you will first have to [download the Claude Desktop app](https://claude.com/product/claude-code?utm_source=google_brand&utm_campaign={campaign}&utm_medium=cpc&utm_content=814260840881&utm_term=claude%20desktop&targetid=kwd-2365857011988&gad_source=1&gad_campaignid=23948930353&gbraid=0AAAAAqwcL8mWHB3q7MlyAwH6E99UQwqKH&gclid=CjwKCAiA8t7YBhB2EiwAzCSaBEIWBb6hsQ51cci8VfzcvuxSK2Rmv3_RJWwoAlgAqEumXx5RsrXIxRoCPRIQAvD_BwE).


Claude Desktop launches ASTER through toolbase as a local MCP server. `tb connect` does not support Claude Desktop yet, so the server is added by hand.

**a. Activate ASTER and set its config at the user level.** Claude Desktop does not start in your ASTER folder, so project-level settings are not seen:

```bash
tb activate aster -u
tb config set aster base_directory /absolute/path/to/aster/workspace -u
tb config show aster                    # check the values come "from user"
```

Set the same way any other config value you need (for example `excalibur_python`, `excalibur_data_dir` and `excalibur_esp_directory` for the Excalibur bundle). Bundles whose required config is missing are skipped.

**b. Find the absolute path of the toolbase command.** Claude Desktop does not use your shell's `PATH`:

```bash
which toolbase                          # e.g. /opt/anaconda3/envs/toolbase/bin/toolbase
```

**c. Add ASTER to the Claude Desktop config.** Open *Settings → Developer → Edit Config* (`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS) and add an `mcpServers` key at the top level of the file, next to the existing keys:

```json
"mcpServers": {
  "aster": {
    "command": "/absolute/path/to/toolbase",
    "args": ["serve", "--call-timeout", "3600"]
  }
}
```

`--call-timeout` raises the per-call limit from the default 60 s so that long retrievals are not killed. 
Check that the file is still valid JSON before restarting:

```bash
python3 -m json.tool ~/Library/Application\ Support/Claude/claude_desktop_config.json > /dev/null && echo VALID
```

**d. Restart Claude Desktop** (Cmd+Q, then reopen). The tools appear under *+ → Connectors → aster*, and the server status under *Settings → Developer*. Logs are in `~/Library/Logs/Claude/mcp-server-aster.log`.

Tips:
- ASTER takes ~20 s to start, longer than Claude Desktop waits for its first tool list. If it is missing from *Connectors*, open a new chat rather than restarting the app.
- For ASTER's full behaviour, create a Claude Desktop *Project* and paste [`aster_system_prompt.md`](aster_system_prompt.md) into its instructions.

### 2. Terminal harnesses with toolbase

toolbase writes the MCP config for supported harnesses. The workflow is **install → activate → connect**:

```bash
tb activate aster
tb connect claude-code      # writes this project's .mcp.json (-u for every session)
claude                      # start the harness from the same folder
```

Other harnesses work the same way: `tb connect codex`, `tb connect opencode`, `tb connect antigravity -u`. Run `tb connect --harnesses` to see which are detected on your machine and `tb connect --list` to see where ASTER is wired.

Useful commands:
- `tb status`: what is active and served here
- `tb serve --dry-run`: preview which tools will be served
- `tb config show aster` / `tb config set aster <key> <value>`: view or change ASTER's config
- `tb logs`: tail the server log

See more toolbase usefull commands directly in the GitHub page: https://github.com/alexr314/toolbase


### 3. Orchestral

ASTER's native framework. Put your API keys in a `.env` file at the root of the repository (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ... depending on the model you use).

**From the repository**, with ASTER's own agent script, system prompt and hooks:

```bash
python run_aster.py
```

Edit `run_aster.py` to change the model or the interface (terminal or web UI).

**From toolbase**, with a generated agent script that loads the active toolkits:

```bash
tb connect orchestral       # writes .toolbase/agent.py
tb orchestral               # runs it
```

## Citations

If you use ASTER in your research, please cite:

- [ASTER: Agentic Science Toolkit for Exoplanet Research (Panek et al., 2026)](https://arxiv.org/abs/2603.26953)

```bibtex
@misc{panek2026asteragenticscience,
      title={ASTER -- Agentic Science Toolkit for Exoplanet Research}, 
      author={Emilie Panek and Alexander Roman and Gaurav Shukla and Leonardo Pagliaro and Katia Matcheva and Konstantin Matchev},
      year={2026},
      eprint={2603.26953},
      archivePrefix={arXiv},
      primaryClass={astro-ph.EP},
      url={https://arxiv.org/abs/2603.26953}, 
}
```
- [Orchestral AI: A Framework for Agent Orchestration (Roman & Roman, 2026)](https://arxiv.org/abs/2601.02577)

```bibtex
@misc{roman2026orchestralaiframeworkagent,
      title={Orchestral AI: A Framework for Agent Orchestration}, 
      author={Alexander Roman and Jacob Roman},
      year={2026},
      eprint={2601.02577},
      archivePrefix={arXiv},
      primaryClass={cs.AI},
      url={https://arxiv.org/abs/2601.02577}, 
}
```

Other applications of Orchestral-AI to science are detailed here: 

- [HEPTAPOD: Orchestrating High Energy Physics Workflows Towards Autonomous Agency (Menzo et al., 2025)](https://arxiv.org/abs/2512.15867)
- [Agentic Diagrammatica: Towards Autonomous Symbolic Computation in High Energy Physics (Menzo et al., 2026)](https://arxiv.org/abs/2603.26990)
- [AI Agents for Variational Quantum Circuit Design (Knipfer et al., 2026)](https://arxiv.org/abs/2602.19387)

