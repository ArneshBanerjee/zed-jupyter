use std::{env, fs};
use zed_extension_api::{self as zed, LanguageServerId, Result};

const SERVER_SCRIPT: &str = include_str!("../server/zed_jupyter_ls.py");
const SERVER_FILENAME: &str = "zed_jupyter_ls.py";

struct JupyterNotebookExtension {
    cached_script_path: Option<String>,
}

impl JupyterNotebookExtension {
    fn server_script_path(&mut self) -> Result<String> {
        if let Some(path) = &self.cached_script_path {
            if fs::metadata(path).is_ok_and(|stat| stat.is_file()) {
                return Ok(path.clone());
            }
        }

        // The extension runs inside a WASM sandbox whose working directory is a
        // dedicated dir for this extension; materialize the bundled server there.
        fs::write(SERVER_FILENAME, SERVER_SCRIPT)
            .map_err(|err| format!("failed to write language server script: {err}"))?;

        let path = env::current_dir()
            .map_err(|err| format!("failed to get extension work dir: {err}"))?
            .join(SERVER_FILENAME)
            .to_string_lossy()
            .to_string();
        self.cached_script_path = Some(path.clone());
        Ok(path)
    }

    fn python_path(worktree: &zed::Worktree) -> Result<String> {
        worktree
            .which("python3")
            .or_else(|| worktree.which("python"))
            .ok_or_else(|| {
                "python3 not found on PATH; the Jupyter Notebook language server requires Python 3"
                    .to_string()
            })
    }
}

impl zed::Extension for JupyterNotebookExtension {
    fn new() -> Self {
        Self {
            cached_script_path: None,
        }
    }

    fn language_server_command(
        &mut self,
        _language_server_id: &LanguageServerId,
        worktree: &zed::Worktree,
    ) -> Result<zed::Command> {
        let python = Self::python_path(worktree)?;
        let script_path = self.server_script_path()?;

        Ok(zed::Command {
            command: python,
            args: vec![script_path],
            env: worktree.shell_env(),
        })
    }
}

zed::register_extension!(JupyterNotebookExtension);
