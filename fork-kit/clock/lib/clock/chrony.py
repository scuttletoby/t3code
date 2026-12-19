"""The chrony settings of the owner role (fork-kit/clock/README.md, Roles): the host's clock (Hyper-V's PTP device)
is chrony's only source, and a step fixes any offset over 1 s at once. chronyd reads this kit's own file (a systemd
drop-in starts it with `-f`), so the packaged chrony.conf stays untouched and package updates go through."""

PHC = '/dev/ptp_hyperv'
CHRONYD = '/usr/sbin/chronyd'
CONF = '/etc/chrony/fork-clock.conf'        # beside chrony.conf (its AppArmor profile reads /etc/chrony/**), not in
#                                             conf.d, so the packaged chrony.conf never reads it
DROP_IN = 'fork-clock.conf'                 # /etc/systemd/system/<chrony unit>.d/<this>
HEADER = '# clock kit: written by clock-install. Do not edit: run the installer again.'


def render(device=PHC):
    return (f'{HEADER}\n'
            '# The host (Hyper-V) clock is the only source: one owner of the VM clock, the same source the kernel\'s\n'
            '# own time sync forces. Poll it 4 times a second, update every 8 s.\n'
            f'refclock PHC {device} poll 3 dpoll -2 offset 0 stratum 2\n'
            '# Step whenever the offset is over 1 s (after a resume or a host jump), slew below it.\n'
            'makestep 1.0 -1\n'
            'driftfile /var/lib/chrony/chrony.drift\n')


def drop_in(chronyd=CHRONYD, conf=CONF):
    """The chrony unit's drop-in: chronyd reads only `conf`, and comes back when it fails (the host clock device can
    appear a little after boot, after `wsl --shutdown`)."""
    return (f'{HEADER}\n'
            '[Unit]\n'
            'StartLimitIntervalSec=0\n'
            '\n'
            '[Service]\n'
            'ExecStart=\n'
            f'ExecStart=!{chronyd} $DAEMON_OPTS -f {conf}\n'
            'Restart=on-failure\n'
            'RestartSec=5\n')
