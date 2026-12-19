"""The chrony settings of the owner role (fork-kit/clock/README.md, Owner): the host's clock (Hyper-V's PTP
device) is chrony's only source, and a step fixes any offset over 1 s at once."""
import re

PHC = '/dev/ptp_hyperv'
CONF_DIR = '/etc/chrony/conf.d'
CONF = CONF_DIR + '/fork-clock.conf'
MAIN = '/etc/chrony/chrony.conf'
HEADER = '# clock kit: written by clock-install. Do not edit: run the installer again.'
MARK = '#fork-clock# '
# lines of chrony.conf that would add a source or override this kit's step rule: chrony.conf reads its confdir
# first (at its top), so a line after it wins over this kit's file
SOURCE_LINE = re.compile(r'^\s*(pool|server|peer|sourcedir|refclock|makestep)\b')
CONFDIR_LINE = re.compile(r'^\s*confdir\s+' + re.escape(CONF_DIR) + r'/?\s*$', re.M)


def render(device=PHC):
    return (f'{HEADER}\n'
            '# The host (Hyper-V) clock is the only source: one owner of the VM clock, the same source the kernel\'s\n'
            '# own time sync forces. Poll it 4 times a second, update every 8 s.\n'
            f'refclock PHC {device} poll 3 dpoll -2 offset 0 stratum 2\n'
            '# Step whenever the offset is over 1 s (after a resume or a host jump), slew below it.\n'
            'makestep 1.0 -1\n')


def includes_conf_dir(main_text):
    return bool(CONFDIR_LINE.search(main_text))


def disable_sources(main_text):
    """chrony.conf with every source and step line commented out with this kit's mark (again: unchanged)."""
    return ''.join(MARK + line if SOURCE_LINE.match(line) else line for line in main_text.splitlines(True))


def restore(main_text):
    """chrony.conf as it was before disable_sources."""
    return ''.join(line[len(MARK):] if line.startswith(MARK) else line for line in main_text.splitlines(True))
