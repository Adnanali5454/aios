#import "ObjCShim.h"
#include <signal.h>
#include <execinfo.h>
#include <fcntl.h>
#include <unistd.h>

NSString *EarTry(void (NS_NOESCAPE ^block)(void)) {
    @try { block(); return nil; }
    @catch (NSException *e) { return [NSString stringWithFormat:@"%@: %@", e.name, e.reason]; }
}

static char gPath[1024];
static void writeNote(const char *head) {
    int fd = open(gPath, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    if (fd < 0) return;
    write(fd, head, strlen(head));
    void *frames[64]; int n = backtrace(frames, 64);
    backtrace_symbols_fd(frames, n, fd);
    close(fd);
}
static void onSignal(int sig) {
    char head[64]; snprintf(head, sizeof head, "signal %d\n", sig);
    writeNote(head);
    signal(sig, SIG_DFL); raise(sig);
}
static void onException(NSException *e) {
    NSString *s = [NSString stringWithFormat:@"exception %@: %@\n%@\n", e.name, e.reason,
                   [[e callStackSymbols] componentsJoinedByString:@"\n"]];
    [s writeToFile:[NSString stringWithUTF8String:gPath] atomically:NO encoding:NSUTF8StringEncoding error:nil];
}
void EarInstallCrashHandlers(NSString *path) {
    strlcpy(gPath, path.fileSystemRepresentation, sizeof gPath);
    NSSetUncaughtExceptionHandler(&onException);
    int sigs[] = {SIGABRT, SIGSEGV, SIGBUS, SIGILL, SIGTRAP, SIGFPE};
    for (int i = 0; i < 6; i++) signal(sigs[i], onSignal);
}
