# status_page README

One fixed command that prints a status page. The page is made by a script kept in a git repository: this role clones the repository at a set version and puts a small wrapper on the PATH that runs the script with the system Python (`python3 -I`) and prints what it prints, with nothing in between. It is read at a keyboard, typed at a shell prompt or over SSH.

There is no timer, no web page, no port and no service. The command and the clone are for root alone, since what the script reads and prints may be private.

## Install It

(1) Set these variables in [/etc/iiab/local_vars.yml](http://FAQ.IIAB.IO#What_is_local_vars.yml_and_how_do_I_customize_it%3F), then run `./runrole status_page` (or `sudo iiab`):

    status_page_install: True
    status_page_enabled: True
    status_page_repo: https://example.org/someone/tools.git
    status_page_script: status/page.py

(2) Optional:

    status_page_version: main          # a branch or a tag
    status_page_args: ["--quiet"]      # passed before the command's own arguments
    status_page_command: /usr/local/bin/status-page
    status_page_dir: /opt/iiab/status-page

A private repository is cloned with root's own git credentials on the box; the role adds none.

## Update It

The script reaches the box with the role, never by hand in the clone: `./runrole status_page` moves the clone to `status_page_version` and resets anything changed in it.

## Remove It

`status_page_enabled: False` and a role run remove the command, without reading the repository; the clone stays until it is deleted.
