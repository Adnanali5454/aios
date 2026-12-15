#import <Foundation/Foundation.h>
/// Runs `block`, catching any Objective-C exception (AVFoundation raises NSException for audio-graph errors,
/// which Swift cannot catch and which otherwise abort the whole app). Returns nil on success, else the reason.
NSString * _Nullable EarTry(void (NS_NOESCAPE ^ _Nonnull block)(void));
/// Installs handlers that write a crash note (exception reason / signal + stack) for upload on next launch.
void EarInstallCrashHandlers(NSString * _Nonnull path);
