// Synthetic fixtures only. Enum values intentionally differ from a real SDK.
#ifndef RTL_LENS_MOCK_READER
#error "This header is reserved for dev/fsdb/mock/check.py"
#endif
#pragma once
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

using bool_T=bool;
using byte_T=unsigned char;
using fsdbVarIdcode=unsigned;
using uint_T=unsigned;
struct fsdbTag64 { unsigned L,H; };
// Force the reader to use the named fields of two distinct digital tag types.
struct fsdbHLTag { unsigned H,L; };
union fsdbXTag { fsdbTag64 tick; fsdbHLTag hltag; double other; };
struct fsdbDumpOffRange { fsdbXTag begin,end; };
enum fsdbRC { FSDB_RC_SUCCESS=18, FSDB_RC_FAILURE=19 };
enum fsdbXTagType { FSDB_XTAG_TYPE_L, FSDB_XTAG_TYPE_HL, FSDB_XTAG_TYPE_FLOAT };
enum fsdbTreeCBType { FSDB_TREE_CBT_SCOPE, FSDB_TREE_CBT_UPSCOPE, FSDB_TREE_CBT_VAR, FSDB_TREE_CBT_BEGIN_TREE, FSDB_TREE_CBT_END_TREE, FSDB_TREE_CBT_END_ALL_TREE, FSDB_TREE_CBT_STRUCT_BEGIN, FSDB_TREE_CBT_STRUCT_END, FSDB_TREE_CBT_RECORD_BEGIN, FSDB_TREE_CBT_RECORD_END, FSDB_TREE_CBT_ARRAY_BEGIN, FSDB_TREE_CBT_ARRAY_END };
enum { FSDB_VT_VCD_WIRE, FSDB_VT_VCD_REG, FSDB_VT_VCD_REG2, FSDB_VT_VCD_INTEGER, FSDB_VT_VCD_TRI, FSDB_VT_VCD_TRI0, FSDB_VT_VCD_TRI1, FSDB_VT_VCD_TRIAND, FSDB_VT_VCD_TRIOR, FSDB_VT_VCD_TRIREG, FSDB_VT_VCD_WAND, FSDB_VT_VCD_WOR, FSDB_VT_VCD_SUPPLY0, FSDB_VT_VCD_SUPPLY1, FSDB_VT_VCD_PARAMETER, FSDB_VT_VCD_REAL, FSDB_VT_MC_MASK=192 };
enum { FSDB_BT_VCD_0=10, FSDB_BT_VCD_1=11, FSDB_BT_VCD_X=14, FSDB_BT_VCD_Z=18 };
enum { FSDB_BYTES_PER_BIT_1B=0, FSDB_BYTES_PER_BIT_2B=1 };
struct fsdbTreeCBDataScope { const char* name; const char* module; };
struct fsdbTreeCBDataVar { const char *name; struct { unsigned idcode; } u; int lbitnum, rbitnum, type, bytes_per_bit; };
using Callback=bool_T (*)(fsdbTreeCBType,void*,void*);
using Tick=std::uint64_t;
inline fsdbTag64 mk(Tick t) { return {unsigned(t),unsigned(t>>32)}; }
inline Tick as_number(fsdbTag64 t) { return (Tick(t.H)<<32)|t.L; }
inline bool sim(const char* s) { auto p=std::getenv("SDK_STUB"); return p && std::strcmp(p,s)==0; }
inline void log_call(const std::string &call) {
    if (const char* path=std::getenv("SDK_AUDIT")) {
        FILE* fp=std::fopen(path,"ab");
        if(!fp) std::abort();
        std::fprintf(fp,"%s\n",call.c_str());
        std::fclose(fp);
    }
}
struct ffrVCIterOne {
    std::vector<std::pair<Tick,std::string>> events;
    unsigned pos=0, width=1;
    byte_T value[4096];
    ffrVCIterOne(unsigned id, Tick start, Tick end) {
        width=(id>=100 && id<116)?4096:(id==2||id==6||id==7||id==9)?4:1;
        std::vector<std::pair<Tick,std::string>> all;
        switch(id) {
        case 1: all={{0,"0"},{10,"1"},{20,"0"},{30,"1"},{40,"0"},{50,"1"}}; break;
        case 2: case 6: case 7: case 9: all={{0,"01xz"},{15,"0011"},{25,"1111"},{25,"xxxx"},{25,"zz00"},{50,"0101"}}; break;
        case 3: all={{0,"0"},{18,"1"}}; break;
        case 8: all={{25,"1"}}; break;
        case 11: break;
        case 12: all={{0,"x"},{(Tick(1)<<32)+3,"z"},{(Tick(1)<<32)+5,"0"}}; break;
        default: for(unsigned i=0;i<260;i++) all.emplace_back(i,std::string(width,(i&1)?'0':'1')); break;
        }
        for(auto &e:all) {
            if(e.first<start) events={{e.first,e.second}};
            else if(e.first<=end) events.push_back(e);
        }
        if(sim("out_of_order")) events={{0,"0"},{20,"1"},{19,"0"}};
        if(sim("same_value")) events={{0,"0"},{10,"0"},{10,"1"},{20,"1"}};
        if(sim("gap_clip") && !events.empty() && events[0].first<start) events[0].first=start;
    }
    int ffrGetBitSize() { return width+sim("bad_width"); }
    int ffrGetByteCount() { return width; }
    int ffrGetBytesPerBit() { return FSDB_BYTES_PER_BIT_1B; }
    bool_T ffrHasIncoreVC() { return !events.empty(); }
    fsdbRC ffrGotoTheFirstVC() { pos=0; return FSDB_RC_SUCCESS; }
    fsdbRC ffrGotoXTag(void* t) {
        auto& tag=*static_cast<fsdbTag64*>(t);
        log_call("seek "+std::to_string(as_number(tag)));
        if(events.empty() || events[0].first>as_number(tag)) return FSDB_RC_FAILURE;
        while(pos+1<events.size() && events[pos+1].first<=as_number(tag)) ++pos;
        tag=mk(events[pos].first);
        return FSDB_RC_SUCCESS;
    }
    fsdbRC ffrGetXTag(void* t) {
        if(pos>=events.size()) return FSDB_RC_FAILURE;
        *static_cast<fsdbTag64*>(t)=mk(events[pos].first);
        return FSDB_RC_SUCCESS;
    }
    fsdbRC ffrGetVC(byte_T** ret) {
        if(pos>=events.size() || sim("read")) return FSDB_RC_FAILURE;
        for(unsigned i=0;i<width;i++) {
            char b=events[pos].second.at(i);
            value[i]=(b=='0'?FSDB_BT_VCD_0:b=='1'?FSDB_BT_VCD_1:b=='x'?FSDB_BT_VCD_X:FSDB_BT_VCD_Z);
        }
        if(sim("unknown_bit")) value[0]=99;
        *ret=value;
        return FSDB_RC_SUCCESS;
    }
    fsdbRC ffrGotoNextVC() { return ++pos<events.size()?FSDB_RC_SUCCESS:FSDB_RC_FAILURE; }
    void ffrFree() { delete this; }
};
using ffrVCTrvsHdl=ffrVCIterOne*;
struct ffrObject {
    Callback cb=nullptr; void* user=nullptr;
    std::vector<unsigned> ids;
    Tick a=0,b=0;
    bool loaded=false, window=false;
    static bool_T ffrIsFSDB(char*) { log_call("check"); return !sim("invalid"); }
    static ffrObject* ffrOpen3(char* path) {
        std::printf("untrusted private SDK output: %s\n",path);
        std::fprintf(stderr,"untrusted private SDK error: %s\n",path);
        log_call("open");
        return sim("open")?nullptr:new ffrObject;
    }
    bool_T ffrHasScopeTree() { return !sim("old"); }
    bool_T ffrHasDumpOffRange() const {
        const char* mode=std::getenv("SDK_STUB");
        return mode && !std::strncmp(mode,"gap",3);
    }
    fsdbDumpOffRange pauses[2]{};
    fsdbRC ffrGetDumpOffRange(uint_T &count, fsdbDumpOffRange *&ranges) {
        log_call("ranges");
        if(sim("gap_fail")) return FSDB_RC_FAILURE;
        count=sim("gap_zero")?0:sim("gap_pair")?2:1;
        ranges=sim("gap_null")?nullptr:pauses;
        auto range=[this](unsigned i,Tick a,Tick b) {
            pauses[i].begin.hltag={unsigned(a>>32),unsigned(a)};
            pauses[i].end.hltag={unsigned(b>>32),unsigned(b)};
        };
        range(0,12,14);
        if(sim("gap_pair")) { range(0,16,17); range(1,12,14); }
        if(sim("gap_end")) range(0,12,15);
        if(sim("gap_bad")) range(0,17,12);
        if(sim("gap_far")) range(0,500,10002);
        if(sim("gap_origin")) range(0,0,0);
        if(sim("gap_big")) range(0,(Tick(1)<<32)+1,(Tick(1)<<32)+2);
        return FSDB_RC_SUCCESS;
    }
    fsdbXTagType ffrGetXTagType() { return sim("analog")?FSDB_XTAG_TYPE_FLOAT:sim("short")?FSDB_XTAG_TYPE_L:FSDB_XTAG_TYPE_HL; }
    const char* ffrGetScaleUnit() { return sim("bad_scale")?"\nsecret\t123":sim("ns")?" 10 NS ":"1ps"; }
    fsdbRC ffrGetMinFsdbTag64(fsdbTag64* tag) { *tag=mk(0); return sim("no_bounds")?FSDB_RC_FAILURE:FSDB_RC_SUCCESS; }
    fsdbRC ffrGetMaxFsdbTag64(fsdbTag64* tag) { *tag=mk((sim("long") || sim("gap_big"))?(Tick(1)<<36):10000); return (sim("no_bounds")||sim("gap_unknown"))?FSDB_RC_FAILURE:FSDB_RC_SUCCESS; }
    fsdbRC ffrSetTreeCBFunc(Callback f,void* p) { cb=f;user=p;return FSDB_RC_SUCCESS; }
    fsdbRC ffrReadScopeVarTree() {
        log_call("tree");
        if(sim("tree")) return FSDB_RC_FAILURE;
        auto enter=[&](const char* n){
            const char* m=sim("untyped") ? nullptr : (std::string(n)=="dut" ? "demo" : "container");
            fsdbTreeCBDataScope s{n,m}; cb(FSDB_TREE_CBT_SCOPE,user,&s);
        };
        auto leave=[&](){cb(FSDB_TREE_CBT_UPSCOPE,user,nullptr);};
        auto var=[&](unsigned id,const char* n,int l=0,int r=0,int type=FSDB_VT_VCD_REG,int bytes=0){
            fsdbTreeCBDataVar data{n,{id},l,r,type,bytes}; cb(FSDB_TREE_CBT_VAR,user,&data);
        };
        cb(FSDB_TREE_CBT_BEGIN_TREE,user,nullptr);
        enter("tb"); enter("dut");
        cb(FSDB_TREE_CBT_STRUCT_BEGIN,user,nullptr);
        var(1000,"clk"); var(1001,"hidden_field");
        cb(FSDB_TREE_CBT_STRUCT_END,user,nullptr);
        var(1,"clk"); var(1,"clk"); var(1,"clk_alias"); var(2,"data [3:0]",3); var(3,"rst_n");
        var(4,"conflict"); var(5,"conflict"); var(6,"array[1][3:0]",3); var(7,"bus",0,3); var(8,"late");
        if(sim("ambiguity")) var(9,"data[3:0]",3);
        var(10,"large",4096); var(11,"empty"); var(12,"delay");
        var(13,"strength",0,0,FSDB_VT_VCD_WIRE,FSDB_BYTES_PER_BIT_2B); var(14,"analog",0,0,FSDB_VT_VCD_REAL);
        var(15,"computed",0,0,FSDB_VT_VCD_REG|128);
        var(16,"disagree[3:0]",3,0); var(16,"disagree[0:3]",0,3);
        var(17,"incorrect[3:0]",0,3);
        if(sim("port_huge")) { var(4097,"edge_port"); var(4098,"bad_port"); }
        if(sim("many_words")) {
            for(unsigned i=0;i<20;i++) var(200+i,("fifo["+std::to_string(i)+"]").c_str());
        }
        for(unsigned i=0;i<16;i++) var(100+i,("wide"+std::to_string(i)).c_str(),4095);
        enter("gen[0]"); var(1,"clk"); leave(); leave();
        enter("dut2"); var(1,"clk"); leave();
        for(int i=0;i<18;i++) { enter(("other"+std::to_string(i)).c_str()); var(1,"valid"); leave(); }
        leave();
        cb(FSDB_TREE_CBT_END_TREE,user,nullptr); return FSDB_RC_SUCCESS;
    }
    fsdbRC ffrResetSignalList() { ids.clear(); log_call("reset"); return FSDB_RC_SUCCESS; }
    fsdbRC ffrAddToSignalList(unsigned id) {
        log_call("add "+std::to_string(id));
        if(sim("port_huge_add") && id==2) return FSDB_RC_FAILURE;
        if(std::find(ids.begin(),ids.end(),id)!=ids.end() || ids.size()==16 || sim("add")) return FSDB_RC_FAILURE;
        ids.push_back(id); return FSDB_RC_SUCCESS;
    }
    fsdbRC ffrSetViewWindow(fsdbXTag *x,fsdbXTag *y) {
        a=(Tick(x->hltag.H)<<32)|x->hltag.L;
        b=(Tick(y->hltag.H)<<32)|y->hltag.L;
        log_call("window "+std::to_string(a)+" "+std::to_string(b));
        window=!sim("ignored");
        return sim("reject")?FSDB_RC_FAILURE:FSDB_RC_SUCCESS;
    }
    unsigned ffrGetMaxVarIdcode() {
        if(sim("port_huge") || sim("port_huge_add") || sim("port_huge_load")) return 4097;
        return sim("port_no_limit") ? 0 : 4096;
    }
    bool_T ffrIsMiddleOrComputedVar(unsigned id) {
        log_call("computed "+std::to_string(id));
        return sim("port_computed");
    }
    bool_T ffrIsInSignalList(unsigned id) {
        auto m=std::getenv("SDK_STUB");
        if (m && std::strncmp(m,"port_",5)==0) {
            if (sim("port_huge")) {
                log_call("member "+std::to_string(id));
                if (id==4097 || id==4098) return false;
            }
            if (id==1 || id==11 || (loaded && id==2 && sim("port_lost"))) return false;
            if (loaded && sim("port_sixteen") && id>=21 && id<37) return true;
            if (loaded && sim("port_seventeen") && id>=21 && id<38) return true;
            if (loaded && !sim("port_empty") && (id==21 || id==22 || (id==23 && sim("port_excess"))))
                return true;
        }
        return !sim("ignored_id") && std::find(ids.begin(),ids.end(),id)!=ids.end();
    }
    bool_T ffrIsViewWindowSet() { log_call("verify"); return window || sim("stale_window"); }
    fsdbRC ffrLoadSignals() {
        log_call("load");
        if(!window || ids.empty() || a>b || loaded) std::abort();
        loaded=true;
        return (sim("load") || sim("port_huge_load"))?FSDB_RC_FAILURE:FSDB_RC_SUCCESS;
    }
    ffrVCTrvsHdl ffrCreateVCTrvsHdl(unsigned id) {
        if(!loaded || std::find(ids.begin(),ids.end(),id)==ids.end()) std::abort();
        log_call("traverse "+std::to_string(id));
        return new ffrVCIterOne(id,a,b);
    }
    fsdbRC ffrUnloadSignals() { log_call("unload"); loaded=false; return FSDB_RC_SUCCESS; }
    void ffrClose() { log_call("close"); delete this; }
};
