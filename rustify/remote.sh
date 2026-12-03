# remote.sh - helper functions that run on the QNX target (ksh).
# Sourced by the job scripts the checker generates; results land in out/.

NAMES=/dev/name/local

# wait_name <name>: up to 5 s for a server to register its name
wait_name() {
    n=0
    while [ ! -e $NAMES/$1 ] && [ $n -lt 250 ]; do sleep 0.02; n=$((n + 1)); done
    [ -e $NAMES/$1 ]
}

# wait_exit <pid> <tenths of a second>: true if the process ended in time
# (polled every 50 ms)
wait_exit() {
    n=0
    while kill -0 $1 2>/dev/null && [ $n -lt $(($2 * 2)) ]; do sleep 0.05; n=$((n + 1)); done
    ! kill -0 $1 2>/dev/null
}

# serve <tag> <limit s> <server> <name> <hold vector | -> <client command...>
#
# Starts the server, runs the client against it and records the client
# transcript, both exit codes and the server log. If a hold vector is given,
# $HOLD_CLIENT is first started with it and killed while it is blocked on the
# server. A client that is still running after the limit is recorded as hung.
serve() {
    tag=$1; limit=$2; server=$3; name=$4; hold=$5; shift 5
    ./$server > out/$tag.srv 2>&1 &
    spid=$!
    if ! wait_name $name; then
        echo no-server > out/$tag.status
        kill -9 $spid 2>/dev/null; wait $spid 2>/dev/null
        echo "@ $tag no-server"
        return
    fi
    if [ "$hold" != "-" ]; then
        $HOLD_CLIENT $hold > out/$tag.hold 2>&1 &
        hpid=$!
        sleep 0.5
        pidin -p $hpid > out/$tag.pidin 2>&1
        kill -9 $hpid
        if wait_exit $hpid 30; then echo died > out/$tag.kill; else echo survived > out/$tag.kill; fi
        wait $hpid 2>/dev/null
    fi
    "$@" > out/$tag.cli 2>&1 &
    cpid=$!
    if wait_exit $cpid $((limit * 10)); then
        wait $cpid; echo $? > out/$tag.crc
        if wait_exit $spid 30; then
            wait $spid; echo $? > out/$tag.src
        else
            kill -9 $spid; wait $spid 2>/dev/null; echo still-running > out/$tag.src
        fi
        echo done > out/$tag.status
    else
        # The client is stuck. Record why before anything is torn down.
        cp out/$tag.cli out/$tag.snap
        pidin -p $cpid > out/$tag.pidin 2>&1
        kill -9 $cpid
        if wait_exit $cpid 10; then echo died > out/$tag.kill; else echo survived > out/$tag.kill; fi
        kill -9 $spid 2>/dev/null; wait $spid 2>/dev/null
        kill -9 $cpid 2>/dev/null; wait $cpid 2>/dev/null
        mv out/$tag.snap out/$tag.cli
        echo hung > out/$tag.status
    fi
    n=0
    while [ -e $NAMES/$name ] && [ $n -lt 150 ]; do sleep 0.02; n=$((n + 1)); done
    echo "@ $tag $(cat out/$tag.status)"
}

# filter <tag> <binary> <input file>: stdin to stdout, exit code recorded
filter() {
    ./$2 < $3 > out/$1.cli 2>&1
    echo $? > out/$1.crc
    echo done > out/$1.status
    echo "@ $1 done"
}
