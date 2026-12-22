# The one place that resolves every file location (Portable Paths Standard, section 2).
# Copy to R/paths.R.  Scripts call here::i_am("path/to/script.R") first.  Never use setwd().
#
# Precedence, highest first: command-line value, environment variable, .env in the repository
# root (the real environment wins), the committed portable_paths.toml ([paths] table of
# KEY = "value" lines), then a neutral default inside the repository.

repo_root <- function() here::here()

.read_kv <- function(file, pattern) {
  if (!file.exists(file)) return(list())
  out <- list()
  for (line in readLines(file, warn = FALSE)) {
    m <- regmatches(line, regexec(pattern, trimws(line)))[[1]]
    if (length(m) == 3) out[[m[2]]] <- gsub("^[\"']|[\"']$", "", trimws(m[3]))
  }
  out
}

.anchor <- function(value) {
  if (grepl("^([A-Za-z]:[/\\\\]|/|~)", value)) path.expand(value) else file.path(repo_root(), value)
}

path_resolve <- function(name, default = NULL, cli = NULL) {
  if (!is.null(cli) && nzchar(cli)) return(path.expand(cli))
  env <- Sys.getenv(name, unset = "")
  if (nzchar(env)) return(path.expand(env))
  dot <- .read_kv(file.path(repo_root(), ".env"), "^(?:export\\s+)?([A-Za-z_][A-Za-z0-9_]*)\\s*=\\s*(.*)$")
  if (!is.null(dot[[name]]) && nzchar(dot[[name]])) return(.anchor(dot[[name]]))
  cfg <- .read_kv(file.path(repo_root(), "portable_paths.toml"), "^([A-Za-z_][A-Za-z0-9_]*)\\s*=\\s*(.*)$")
  if (!is.null(cfg[[name]]) && nzchar(cfg[[name]])) return(.anchor(cfg[[name]]))
  if (!is.null(default)) .anchor(default) else NULL
}

path_require <- function(name, default = NULL, cli = NULL, must_exist = TRUE) {
  p <- path_resolve(name, default, cli)
  if (is.null(p) || (must_exist && !file.exists(p))) {
    stop(sprintf(paste0("%s is not set or does not exist. Set the environment variable %s ",
                        "(see .env.example in the repository root), or pass it on the command line."),
                 name, name), call. = FALSE)
  }
  p
}

DATA_ROOT <- path_resolve("DATA_ROOT", "data")
OUTPUT_ROOT <- path_resolve("OUTPUT_ROOT", "outputs")

# Self check without testthat: returns TRUE or stops with the first failing expectation.
paths_self_check <- function() {
  old <- Sys.getenv("PATHS_SELF_CHECK_ROOT", unset = NA)
  on.exit(if (is.na(old)) Sys.unsetenv("PATHS_SELF_CHECK_ROOT") else Sys.setenv(PATHS_SELF_CHECK_ROOT = old))
  Sys.setenv(PATHS_SELF_CHECK_ROOT = "/from/env")
  stopifnot(identical(path_resolve("PATHS_SELF_CHECK_ROOT", "data"), "/from/env"))
  stopifnot(identical(path_resolve("PATHS_SELF_CHECK_ROOT", "data", cli = "/from/cli"), "/from/cli"))
  Sys.unsetenv("PATHS_SELF_CHECK_ROOT")
  stopifnot(identical(path_resolve("PATHS_SELF_CHECK_ROOT", "data"), file.path(repo_root(), "data")))
  err <- tryCatch(path_require("PATHS_SELF_CHECK_MISSING"), error = function(e) conditionMessage(e))
  stopifnot(grepl("PATHS_SELF_CHECK_MISSING", err), grepl(".env.example", err, fixed = TRUE))
  TRUE
}
