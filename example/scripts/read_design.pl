# Static example. The reader is never invoked.
use strict;
use warnings;

sub design_sources {
    open my $list, '<', 'design.f' or die $!;
    my @sources = <$list>;
    close $list;
    return @sources;
}
