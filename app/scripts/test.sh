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
# of swift test is not enough: the helper is found as its descendant.
limited() {
  exec perl -e '
    use POSIX ();
    my $limit = shift;
    my $pid = fork // die "fork: $!";
    if (!$pid) { exec @ARGV or POSIX::_exit(127) }
    my $family = sub {
      my %kids;
      for (`ps -axo pid=,ppid=`) { my ($p, $pp) = split; push @{$kids{$pp}}, $p }
      my @all = my @next = ($pid);
      while (@next) { @next = map { @{$kids{$_} || []} } @next; push @all, @next }
      @all;
    };
    my $end = sub {
      my @all = $family->();
      kill "TERM", @all;
      sleep 2;
      kill "KILL", @all;
      waitpid $pid, 0;
      exit shift;
    };
    $SIG{INT} = sub { $end->(130) };
    $SIG{TERM} = $SIG{HUP} = sub { $end->(143) };
    $SIG{ALRM} = sub {
      print STDERR "\ntest.sh: stopped after $limit s (FREEFALL_TEST_LIMIT). ",
        "A test that says \"started\" above but never \"passed\" or \"failed\" is the one that hangs.\n";
      $end->(124);
    };
    alarm $limit;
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
