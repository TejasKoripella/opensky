#!/bin/sh
# Run the Swift test suite.
#
# With full Xcode, plain `swift test` works. With Command Line Tools only,
# SwiftPM cannot locate swift-testing's Testing.framework for the test runner
# it synthesises, so plain `swift test` builds but runs zero tests. Passing the
# framework path to every target fixes that. Newer Command Line Tools (Swift
# 6.3) also keep the framework's lib_TestingInterop.dylib in a separate lib
# folder, which needs its own rpath. Extra arguments go to swift test
# (for example: scripts/test.sh --filter ParserTests).
#
# A test that never ends used to hold the terminal, the build folder and its
# memory until someone found the helper process and killed it. The whole run,
# build included, now stops after FREEFALL_TEST_LIMIT seconds (default 300; a
# full run takes under a minute) and exits 124. 0 means no limit.
set -eu
# Never the real ai.freefall.app Keychain items: a suite that forgets to set
# KeychainStore.service still reads and writes a throwaway one.
export FREEFALL_KEYCHAIN_SERVICE="${FREEFALL_KEYCHAIN_SERVICE:-ai.freefall.tests}"
cd "$(dirname "$0")/.."
LIMIT="${FREEFALL_TEST_LIMIT:-300}"
case "$LIMIT" in ''|*[!0-9]*) echo "FREEFALL_TEST_LIMIT must be whole seconds, not $LIMIT" >&2; exit 2 ;; esac
# Run "$@", and on the time limit, Ctrl-C or a kill end everything it started.
# SwiftPM gives the test helper a process group of its own, so ending the group
# of swift test is not enough: the helper is found as its descendant. The
# command gets its own session, so that Ctrl-C reaches only this wrapper;
# otherwise swift test could exit first and leave a helper nobody can trace.
limited() {
  exec perl -e '
    use POSIX qw(:signal_h :sys_wait_h);
    my $limit = shift;
    my %code = (INT => 130, QUIT => 131, TERM => 143, HUP => 143, ALRM => 124);
    # Signals wait until the handlers know the child.
    my $held = POSIX::SigSet->new(SIGINT, SIGQUIT, SIGTERM, SIGHUP, SIGALRM);
    my $before = POSIX::SigSet->new;
    sigprocmask(SIG_BLOCK, $held, $before);
    my $pid = fork // die "fork: $!";
    if (!$pid) {
      POSIX::setsid();
      sigprocmask(SIG_SETMASK, $before);
      exec @ARGV or POSIX::_exit(127);
    }
    # Running processes: pid => [parent, start time]. The start time tells a
    # process from a later one that got the same number.
    my $running = sub {
      map { /^\s*(\d+)\s+(\d+)\s+([^Z\s]\S*)\s+(.*?)\s*$/ ? ($1 => [$2, $4]) : () }
        `LC_ALL=C ps -axo pid=,ppid=,stat=,lstart=`;
    };
    # The child and all its descendants, as pid => start time.
    my $family = sub {
      my %run = $running->();
      my %kids;
      push @{$kids{$run{$_}[0]}}, $_ for keys %run;
      my @all = my @next = ($pid);
      while (@next) { @next = map { @{$kids{$_} || []} } @next; push @all, @next }
      map { $_ => $run{$_}[1] } grep { $run{$_} } @all;
    };
    # Those of the given processes that still run, plus their children.
    my $still = sub {
      my %was = @_;
      my %run = $running->();
      my %same = map { $_ => $was{$_} } grep { $run{$_} && $run{$_}[1] eq $was{$_} } keys %was;
      $same{$_} //= $run{$_}[1] for grep { $same{$run{$_}[0]} } keys %run;
      %same;
    };
    my $end = sub {
      my $sig = shift;
      $SIG{$_} = "IGNORE" for keys %code;
      print STDERR "\ntest.sh: stopped after $limit s (FREEFALL_TEST_LIMIT). ",
        "A test that says \"started\" above but never \"passed\" or \"failed\" is the one that hangs.\n"
        if $sig eq "ALRM";
      my %left = $family->();
      kill "TERM", keys %left;
      # Two seconds to go quietly, then KILL what is still the same process.
      for my $try (1 .. 20) {
        select undef, undef, undef, 0.1;
        %left = $still->(%left) or last;
      }
      kill "KILL", keys %left;
      waitpid $pid, 0;
      exit $code{$sig};
    };
    $SIG{$_} = $end for keys %code;
    alarm $limit;
    sigprocmask(SIG_SETMASK, $before);
    waitpid $pid, 0;
    exit($? & 127 ? 128 + ($? & 127) : $? >> 8);
  ' "$LIMIT" "$@"
}
CLT_FW=/Library/Developer/CommandLineTools/Library/Developer/Frameworks
CLT_LIB=/Library/Developer/CommandLineTools/Library/Developer/usr/lib
if [ -d "$CLT_FW/Testing.framework" ] && ! xcrun --show-sdk-platform-path >/dev/null 2>&1; then
  limited swift test \
    -Xswiftc -F -Xswiftc "$CLT_FW" \
    -Xlinker -rpath -Xlinker "$CLT_FW" \
    -Xlinker -rpath -Xlinker "$CLT_LIB" \
    "$@"
fi
limited swift test "$@"
