# git_hooks README

System-wide git hooks for every user and every repository on the box. The role copies them to `/etc/git-hooks` and points git's system-wide `core.hooksPath` there. They keep GitHub tokens out of commits, commit messages and pushes; [files/README.md](files/README.md) says what each one checks.

There is no timer, no service, no port and no web page.

## Install It

The ERPNext role runs this role when it installs the bench. On its own, on any box, run `./runrole git_hooks`. Both switches are on in [vars/default_vars.yml](../../vars/default_vars.yml):

    git_hooks_install: True
    git_hooks_enabled: True

Optional, in [/etc/iiab/local_vars.yml](http://FAQ.IIAB.IO#What_is_local_vars.yml_and_how_do_I_customize_it%3F):

    git_hooks_dir: /etc/git-hooks

## Update It

A changed hook reaches a box with `./runrole git_hooks`. It copies each hook again and sets `core.hooksPath`, and changes nothing else on the box besides IIAB's own records of the role (`/etc/iiab/iiab.ini`, `/etc/iiab/iiab_state.yml`).

## What It Copies

The files of `files/`, one by one, owned by root: the three hooks with mode 0755, the README with 0644. Any other file in the folder, such as a hook that another role puts there, stays as it is: the role never removes a file.

## Stop It

`git_hooks_enabled: False` and a role run leave the hooks and `core.hooksPath` as they are, and later runs no longer update them. `git_hooks_install: False` also keeps the ERPNext role from installing them.
