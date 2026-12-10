# Edit decision list for the Steve+Jenny clip (master clip 1). Frames are 30 fps frame indexes in each feed's local time (frame = local_s * 30).
S="steve"; J="jenny"
def fr(t): return int(round(t*30))
SEGS=[  # (feed, start_s, end_s, label)   times are local seconds snapped to frames below
 (S,337.433,339.167,"Steve: if you don't mind ... a little bit about"),
 (S,341.533,345.200,"Steve: what makes Televerde unique ... company?"),
 (J,346.900,348.300,"Jenny: So Televerde"),
 (J,349.033,350.500,"Jenny: has been around for thirty years"),
 (J,351.467,353.000,"Jenny: and it was founded"),
 (J,353.633,356.300,"Jenny: with the mission in mind."),
 (J,380.500,385.300,"Jenny: He was a career sales guy ... tech companies"),
 (J,386.500,398.300,"Jenny: and he was introduced ... call center."),
 (J,398.867,400.133,"Jenny: And it was"),
 (J,401.533,409.400,"Jenny: maybe six or seven women ... BDR type services."),
 (J,409.933,412.300,"Jenny: And when he was introduced to it, he immediately"),
 (J,412.767,420.233,"Jenny: had the vision ... a global organization"),
 (J,427.500,432.300,"Jenny: But we're about 700 employees ... and we have"),
 (J,432.667,439.533,"Jenny: engagement centers ... both locations."),
]
SEGF=[(f,fr(a),fr(b),l) for f,a,b,l in SEGS]
EXPECT=("if you don't mind, could you tell us a little bit about what makes Televerde unique and how you got introduced into this company? "
 "So Televerde has been around for thirty years and it was founded with the mission in mind. "
 "He was a career sales guy, sales leader at IBM and a multitude of other tech companies and he was introduced to an opportunity to co-fund and invest in Televerde. "
 "So he was brought to a prison facility in Phoenix, Arizona and walked into a trailer that was a call center. And it was maybe six or seven women that were inmates in the Department of Corrections, and they were to provide SDR and BDR type services. "
 "And when he was introduced to it, he immediately had the vision and thought it was brilliant. And so he invested in it and grew it to what it is today, which is a global organization But we're about seven hundred employees strong across the globe, and we have engagement centers in Arizona and Indiana that are staffed inside of the Department of Corrections for Women in both locations.")
if __name__=="__main__":
    tot=sum(b-a for _,a,b,_ in SEGF); print("frames",tot,"seconds %.3f"%(tot/30))
    for f,a,b,l in SEGF: print(f,a,b,b-a,l)
