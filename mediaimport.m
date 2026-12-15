#import <Foundation/Foundation.h>
#import <Photos/Photos.h>
#import <sys/stat.h>
#import <fcntl.h>
#import <unistd.h>
#import <errno.h>

int main(int argc, char *argv[]) {
    @autoreleasepool {
        if (argc != 2) {
            fprintf(stderr, "usage: mediaimport <video>\n");
            return 2;
        }
        const char *path = argv[1];

        if (strcmp(path, "--clear") == 0) {
            PHFetchResult *all = [PHAsset fetchAssetsWithOptions:nil];
            NSUInteger n = all.count;
            if (n == 0) { printf("EMPTY\n"); return 0; }
            NSError *derr = nil;
            BOOL dok = [[PHPhotoLibrary sharedPhotoLibrary] performChangesAndWait:^{
                [PHAssetChangeRequest deleteAssets:all];
            } error:&derr];
            if (!dok) {
                fprintf(stderr, "delete failed (auth=%ld): %s\n",
                        (long)[PHPhotoLibrary authorizationStatus],
                        derr.description.UTF8String ?: "unknown");
                return 1;
            }
            printf("DELETED %lu\n", (unsigned long)n);
            return 0;
        }

        if (strcmp(path, "--purge") == 0) {
            // Xoá vĩnh viễn các mục trong "Recently Deleted" (API ẩn, có thể không chạy trên iOS 16+)
            PHFetchResult *cols = [PHAssetCollection
                fetchAssetCollectionsWithType:PHAssetCollectionTypeSmartAlbum
                                      subtype:(PHAssetCollectionSubtype)1000000201
                                      options:nil];
            NSMutableArray *items = [NSMutableArray array];
            for (PHAssetCollection *col in cols) {
                PHFetchResult *r = [PHAsset fetchAssetsInAssetCollection:col options:nil];
                for (PHAsset *a in r) [items addObject:a];
            }
            if (items.count == 0) {
                printf("TRASH_EMPTY_OR_LOCKED (albums=%lu)\n", (unsigned long)cols.count);
                return 0;
            }
            SEL sel = NSSelectorFromString(@"expungeAssets:");
            if (![PHAssetChangeRequest respondsToSelector:sel]) {
                fprintf(stderr, "expungeAssets not available\n");
                return 1;
            }
            NSError *perr = nil;
            BOOL pok = [[PHPhotoLibrary sharedPhotoLibrary] performChangesAndWait:^{
                [PHAssetChangeRequest performSelector:sel withObject:items];
            } error:&perr];
            if (!pok) {
                fprintf(stderr, "purge failed: %s\n", perr.description.UTF8String ?: "unknown");
                return 1;
            }
            printf("PURGED %lu\n", (unsigned long)items.count);
            return 0;
        }

        struct stat st;
        int sr = stat(path, &st);
        int se = errno;
        int fd = (sr == 0) ? open(path, O_RDONLY) : -1;
        int oe = errno;
        if (fd >= 0) close(fd);
        BOOL nsfm = [[NSFileManager defaultManager] fileExistsAtPath:@(path)];
        char cwd[1024] = "?";
        getcwd(cwd, sizeof cwd);

        if (sr != 0 || fd < 0) {
            fprintf(stderr, "file not readable: path=%s uid=%d cwd=%s stat=%d(%s) open=%s nsfm=%d\n",
                    path, (int)getuid(), cwd, sr, sr ? strerror(se) : "ok",
                    fd < 0 ? strerror(oe) : "ok", (int)nsfm);
            return 3;
        }

        NSURL *url = [NSURL fileURLWithPath:@(path)];
        __block NSString *assetId = nil;
        NSError *error = nil;
        BOOL ok = [[PHPhotoLibrary sharedPhotoLibrary] performChangesAndWait:^{
            PHAssetChangeRequest *req =
                [PHAssetChangeRequest creationRequestForAssetFromVideoAtFileURL:url];
            assetId = req.placeholderForCreatedAsset.localIdentifier;
        } error:&error];

        if (!ok || !assetId) {
            fprintf(stderr, "import failed (auth=%ld): %s\n",
                    (long)[PHPhotoLibrary authorizationStatus],
                    error.description.UTF8String ?: "unsupported video");
            return 1;
        }
        printf("OK %s\n", assetId.UTF8String);
    }
    return 0;
}
