# git_files README

Files copied from a git repository to set places on the box. The role clones the repository at a set version and copies the files it tracks, each to the place the list in local_vars gives it. It is a way to keep a few configuration files in a repository, change them by pull request, and have the box take each new version with a role run.

There is no port and no web page, and no timer unless `git_files_timers` asks for one. The clone is for root alone, since the files may be private.

## Install It

(1) Set these variables in [/etc/iiab/local_vars.yml](http://FAQ.IIAB.IO#What_is_local_vars.yml_and_how_do_I_customize_it%3F), then run `./runrole git_files` (or `sudo iiab`):

    git_files_install: True
    git_files_enabled: True
    git_files_repo: https://example.org/someone/config.git
    git_files_list:
      - src: notes.txt              # a file of the repository: copied to dest
        dest: /srv/notes.txt
      - src: scripts                # a folder: each file it tracks is copied under dest
        dest: /usr/local/scripts

(2) Optional:

    git_files_version: main          # a branch or a tag
    git_files_dir: /opt/iiab/git-files

(3) Optional, commands that run on a calendar, usually files copied above:

    git_files_timers:
      - name: tidy
        command: /usr/local/sbin/tidy --all
        calendar: "*-*-* 02:10:00"     # as systemd writes a time
        timeout: 30min                 # an hour by default

(4) Optional, packages of the system that the files need:

    git_files_packages: [python3-yaml]

(5) Optional, files that hold secrets, whose content is kept in local_vars and in no repository (see "Secrets" below):

    git_files_secrets:
      - dest: /root/.config/tidy/settings.json
        content:
          user: someone
          password: "..."

(6) Optional, values to set in a YAML file that a program on the box writes too (see "Values In A Program's Own Settings" below):

    git_files_merge:
      - src: tidy-settings.yaml        # a YAML file of the repository, which holds these values alone
        dest: /root/.tidy/config.yaml

Each timer's command runs as root from a systemd timer named `git-files-NAME`, and `journalctl -u git-files-NAME` shows its runs. A timer that leaves the list is stopped and its two files are removed at the next role run.

A private repository is cloned with root's own git credentials on the box; the role adds none.

## What It Copies

Only the plain files the repository tracks: a link or a submodule in the repository, a name that git has to quote, or a name with a `$`, stops the run. A `src` is a path, never a pattern. A folder on the box may hold other files besides the copied ones, such as logs or caches: they stay as they are. The role never deletes a file on the box, so a file removed from the repository stays on the box until it is deleted by hand.

A file already on the box keeps its owner, group and mode, so an executable bit set later in the repository does not reach it; a new one gets 0755 when git marks it executable, else 0644. A destination folder that does not exist is made for root alone (0700). A place on the box that is a link or a folder, two files for one place, or a `dest` ending in `/`, stops the run. A file the repository's `.gitattributes` converts on checkout is compared as git would see it.

A file whose name ends in `.json` is read before anything is copied. One that does not parse stops the run and is named, so it never replaces a file that works.

## A File Changed On The Box

The clone's git folder keeps a record of what the role copied to each place (`.git/git-files-copied.json`), written once every copy of a run is done. Before it copies anything, the role compares each file on the box with that record and with the version it is about to copy. A file that matches neither was changed on the box (for a place the role never copied to, only the version about to be copied counts), and the role stops without copying anything, naming the file. Bring the change into the repository and run the role again; or set `git_files_overwrite: True` for one run to copy over it. A run that stops halfway leaves the record as it was. In check mode (`--check`) the role reports the same changes against the version the clone is on; it needs the clone of a first run.

A file that a program on the box also writes to stops the run each time that program changes it; keep such a file out of the list. When it's YAML, `git_files_merge` sets values in it and leaves the rest.

## Values In A Program's Own Settings

Each value of the repository's file is set in the file on the box, and all the rest there stays as it is, comments too. A mapping is followed key by key. Anything else counts as one value, so a list replaces a list, and the comments inside it go. New keys come after the last one of their section. A file that doesn't exist is made for root alone (0600), and one that does keeps its owner and mode.

The file on the box may hold a password or a key. The role shows nothing of it, except the names of keys that the repository's file gives too.

A value that someone changed on the box stops the run before anything is copied, and the message names its key. A value emptied there counts too. On the first run, that's a value already there that differs from the repository's, unless it's empty. Bring it into the repository, or set `git_files_overwrite: True` for one run to write over it. The role keeps the values it set in `.git/git-files-merged.json` of its clone, so a new version of the repository replaces the older value.

A key deleted on the box comes back at the next run. A key that leaves the repository's file stays on the box until it's deleted by hand. The run also stops when the file on the box is a link or doesn't read as YAML, and then tells the line and not what stands there. A few rare forms of YAML can't be changed in place, such as a mapping that another key uses by its name (`*name`), and stop it too.

## Secrets

A file of `git_files_secrets` is written from local_vars at every run, with mode 0600, and its folder is made for root alone when it doesn't exist. A `content` with keys, or a list, is written as JSON, and a text is written as it stands. Change it in local_vars, since a change made in the file itself is written over. The role doesn't show the content: when such a file can't be written, Ansible only says that the output was hidden.

`iiab-diagnostics` copies `local_vars.yml` into a file that everyone on the box can read. It masks a line whose key ends in `password`, `passphrase` or `psk` and nothing else, so give such a name to every secret, on a line of its own that doesn't start with a dash. Write the value in quotes on that same line. A secret that holds `{{` or `{%` needs the tag `!unsafe` before the quotes, since Ansible otherwise takes it for a template and shows the line in its error.

A mistake in the quotes makes Ansible print that line too, before the role starts. This prints only where the mistake is, and nothing when there is none:

    python3 -Ic 'import yaml; yaml.compose(open("/etc/iiab/local_vars.yml"))' 2>&1 | grep -o 'line [0-9]*, column [0-9]*' | tail -1

Delete a secret that is no longer used instead of commenting it out, since a line that starts with `# ` isn't masked.

A file that leaves the list stays on the box, like any other file here, until it's deleted by hand.

## Update It

A new version reaches the box with the role, never by hand in the clone: `./runrole git_files` moves the clone to `git_files_version`, resetting anything changed in it, and copies the files again.

## Stop It

`git_files_enabled: False` and a role run leave every file where it is, without reading the repository, and later runs no longer update them. The timers are stopped and removed. The clone stays until it is deleted.
