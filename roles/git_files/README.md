# git_files README

Files copied from a git repository to set places on the box. The role clones the repository at a set version and copies the files it tracks, each to the place the list in local_vars gives it. It is a way to keep a few configuration files in a repository, change them by pull request, and have the box take each new version with a role run.

There is no timer, no service, no port and no web page. The clone is for root alone, since the files may be private.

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

A private repository is cloned with root's own git credentials on the box; the role adds none.

## What It Copies

Only the files the repository tracks, with the mode the clone gives them (git keeps the executable bit). A folder on the box may hold other files besides them, such as logs or caches: they stay as they are. The role never deletes a file on the box, so a file removed from the repository stays on the box until it is deleted by hand. A destination folder that does not exist is made for root alone (0700).

## A File Changed On The Box

Before it copies anything, the role compares each file on the box with the version it copied at its last run (on the first run, the version it has just cloned). When one differs, the file was changed on the box, and the role stops without copying anything, naming the file. Bring the change into the repository and run the role again; or set `git_files_overwrite: True` for one run to copy over it.

A file that a program on the box also writes to stops the run each time that program changes it; keep such a file out of the list.

## Update It

A new version reaches the box with the role, never by hand in the clone: `./runrole git_files` moves the clone to `git_files_version`, resetting anything changed in it, and copies the files again.

## Stop It

`git_files_enabled: False` and a role run leave every file where it is, without reading the repository, and later runs no longer update them. The clone stays until it is deleted.
